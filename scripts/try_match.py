from tracker.notion_store import list_applications
from tracker.matcher import find_row

apps = list_applications()

tests = [
    ("SpaceXSI", "Software Engineer, Model Lifecycle and Signals", "no-reply@ashbyhq.com"),
    ("Charta Health", "EPD - SF Forward Deployed Engineer", "no-reply@ashbyhq.com"),
    ("TryPallet", "", "sam.sumiya@trypallet.com"),
    ("Aquatic Capital Management", "", "recruiting@aquatic.com"),
    ("Dirac, Inc.", "", "no-reply@us.greenhouse-mail.io"),
    ("Citadel | Citadel Securities", "Software Engineering", "no-reply@citadel.com"),
    ("Qualcomm", "Machine Learning Engineer", ""),
    ("Qualcomm", "", ""),
    ("Shield AI", "Software Development Engineer - New Graduate", ""),
    ("Capgemini", "", "HRsystem@capgemini.com"),
    ("Milliman", "", ""),
    ("Chime", "", ""),
    ("Totally Unknown Co", "", "hr@unknown.io"),
]

for company, role, sender in tests:
    m = find_row(company, role, sender, apps)
    if m["row"]:
        found = f"{m['row']['company']} | {m['row']['role']} | {m['row']['status']}"
    else:
        found = [f"{a['company']} | {a['role'][:30]}" for a in m["candidates"]]
    print(f"{company:<30} {m['result']:<10} {m['score']:.2f}  {found}")