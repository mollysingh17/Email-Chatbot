import pytest

from fresh_jobs.choose.filters import check_location, check_title, classify, load_rules
from fresh_jobs.choose.judge import decide, pay_too_high, stated_years, years_too_many

RULES = load_rules()
GOOD_FACTS = {"min_years": 0, "level": "entry", "degree": "bachelors_or_less", "clearance_quote": "", "internship": False, "work": "general_software"}


@pytest.mark.parametrize("place, area", [
    ("New York, NY", "NYC"),
    ("US-NY-New York", "NYC"),
    ("Jersey City, NJ", "NYC"),
    ("Newark, NJ", "NYC"),
    ("Newark, CA", "SF Bay"),
    ("Iselin, NJ", "NYC commute (check)"),
    ("Stamford, CT", "Other US"),
    ("Princeton, NJ", "Other US"),
    ("San Jose, CA", "SF Bay"),
    ("Dublin, CA", "SF Bay"),
    ("US-CA-San Diego", "SoCal"),
    ("Washington, DC", "DC area"),
    ("Arlington, VA", "DC area"),
    ("Arlington, TX", "Other US"),
    ("Arlington, TX, United States", "Other US"),
    ("Arlington, TX 76011, USA", "Other US"),
    ("Pasadena, TX, US", "Other US"),
    ("Newark, DE, United States", "Other US"),
    ("Newark, Delaware, United States", "Other US"),
    ("Arlington, VA, United States", "DC area"),
    ("New York, NY, United States", "NYC"),
    ("CA, United States", "Remote US"),
    ("Rosemead, CA", "SoCal"),
    ("Ontario, CA", "SoCal"),
    ("Rosemead Hills, CA", "Other US"),
    ("Ontario, OR", "Other US"),
    ("Damascus, OR", "Other US"),
    ("Remote", "Remote US"),
    ("Remote, United States", "Remote US"),
    ("London, KY", "Other US"),
    ("Paris, TX", "Other US"),
    ("Vancouver, WA", "Other US"),
    ("Austin, TX or San Francisco, CA", "SF Bay"),
    ("New York, NY; London, UK", "NYC"),
])
def test_us_places_get_the_right_area(place, area):
    assert check_location(RULES, place)[0] == area


@pytest.mark.parametrize("place", [
    "London", "Dublin, Ireland", "Toronto, ON", "Vancouver, BC", "Bangalore, India",
    "Toronto, CA", "Toronto, Ontario, CA", "Vancouver, CA", "Montr\u00e9al, CA", "Alberta, CA", "Ontario, Canada",
    "IN-KA-Bengaluru", "Remote - Canada", "Remote - Poland", "London / Toronto",
])
def test_foreign_places_are_dropped(place):
    job = classify(RULES, {"title": "Software Engineer", "location": place})
    assert (job["verdict"], job["reason"]) == ("drop", "outside US")


@pytest.mark.parametrize("place", ["", None, "TBD", "Global", "2 Locations"])
def test_unclear_places_are_checked_not_lost(place):
    job = classify(RULES, {"title": "Software Engineer", "location": place})
    assert (job["verdict"], job["area"]) == ("flag", "Unknown")


@pytest.mark.parametrize("title", [
    "Senior Software Engineer", "Software Engineer III", "Data Engineer, Mid", "Mid-Level Software Engineer",
    "Founding Engineer", "Site Reliability Engineer, Vice-President", "Member of Technical Staff, TLM", "QA Engineer",
    "Salesforce Admin", "System Admin",
])
def test_titles_that_are_dropped(title):
    assert check_title(RULES, title)[0] == "drop"


@pytest.mark.parametrize("title", [
    "Software Engineer", "Software Engineer I", "Junior/Mid Software Engineer", "Software Engineer - Mid-Atlantic",
    "Member of Technical Staff", "Software Engineer - Barista Tools",
    "Software Engineer I, Partner Portal & Admin",
])
def test_titles_that_are_kept(title):
    assert check_title(RULES, title)[0] == "keep"


@pytest.mark.parametrize("text", [
    "$200,000 - $250,000", "$210K to $260K", "$200k–$240k", "$205,000.00 - $250,000.00",
    "$210,000 USD - $250,000 USD", "$210,000/year - $250,000/year", "$210,000.00 per year to $250,000.00 per year",
])
def test_pay_starting_at_200k_or_more_is_too_high(text):
    assert pay_too_high(text)


@pytest.mark.parametrize("text", [
    "$199,999 - $300,000",
    "$180k - $220k",
    "$180,000 USD - $220,000 USD",
    "$120,000 USD - $150,000 USD in Austin, $210,000 - $250,000 in New York",
    "$120,000 - $150,000 in Austin, $210,000 - $250,000 in New York",
    "$30 - $45 per hour",
    "We raised $250,000",
    "Pay depends on experience",
])
def test_other_pay_is_not_dropped(text):
    assert pay_too_high(text) is None


@pytest.mark.parametrize("text, years", [
    ("0-2 years of professional experience", 0),
    ("2+ years of experience", 2),
    ("2-4 years of experience", 2),
    ("3+ years of experience", 3),
    ("4–6 years of relevant experience", 4),
    ("5 or more years of software experience", 5),
    ("1 year of Java experience\n4 years of Python experience", 4),
    ("Level 1: 0 years of experience\nLevel 2: 3 years of experience", 0),
    ("Level 2: 3 years of experience\nLevel 3: 5 years of experience", 3),
])
def test_required_years_are_read(text, years):
    assert stated_years(text) == years
    assert bool(years_too_many(text)) == (years > 2)


@pytest.mark.parametrize("text", [
    "3+ years of experience preferred",
    "Ideally 5 years of experience",
    "10 years of experience in lieu of a degree",
    "Bachelor's and 5 years of experience, or Master's and 3 years of experience",
    "Our team brings 20 years of experience",
])
def test_years_that_are_not_required_are_ignored(text):
    assert stated_years(text) == 0


@pytest.mark.parametrize("facts, description, verdict, reason", [
    ({}, "Build our backend", "keep", "passes"),
    ({"min_years": 2}, "Build our backend", "keep", "passes"),
    ({"min_years": 3}, "Build our backend", "drop", "needs 3 years"),
    ({"internship": True}, "Build our backend", "drop", "internship"),
    ({"work": "embedded"}, "Write firmware", "keep", "passes"),
    ({"work": "test"}, "Test our software", "drop", "mostly test work"),
    ({}, "Pay: $220,000 - $260,000", "drop", "pay starts at $220k"),
    ({}, "5+ years of experience", "drop", "needs 5 years (code)"),
])
def test_final_keep_or_drop(facts, description, verdict, reason):
    assert decide({**GOOD_FACTS, **facts}, description) == (verdict, reason)
    