You get one job posting: company, title, and the description. Company blurbs, pay, benefits, legal text, and preferred or nice-to-have sections have already been removed. Fill in the facts below from what the description actually says, not from the title alone.

Where requirements live: postings put requirements under many different headings, for example "Requirements", "Qualifications", "Basic Qualifications", "What you'll need", "What we're looking for", "About you", "Who you are", "You might thrive in this role if you", "You may be a good fit if". Treat every one of these as required. Only lines or sections clearly marked optional are optional: "preferred", "nice to have", "bonus", "a plus", "we'd love", "extra credit".

min_years: the fewest years of work experience the posting requires from someone with only a bachelor's degree.
- Read every required section, including ones with friendly headings like "You might thrive in this role if you".
- A range means its lower end: "2-4 years" is 2, "1 to 3 years" is 1.
- "Bachelor's and N years" means N. "Bachelor's, or N years of experience in place of a degree" means 0 for that line only, because the degree alone is enough. Other required lines that ask for years still count.
- "Bachelor's and 3 years, or master's and 1 year" means 3, the bachelor's path.
- Years asked for one skill or tool ("3+ years of Python") count too. If required lines give different numbers, use the biggest.
- When one posting covers several levels of the same job and gives different years for each (for example "two years for Software Engineer 2, five years for Software Engineer 3", or separate qualifications for level 2 and level 3), use only the lowest level's years. If the lowest level has no years listed, it is 0. The rule about using the biggest number applies only inside that one level.
- "0-2 years", "new grad", "recent graduate", or no number at all means 0.
- Ignore numbers in optional sections and in sentences about the company or the team.

level: the lowest level this posting will hire at.
- entry: new grad, junior, associate, level I or II, early career, or 0 to 2 years of general software experience.
- experienced: the posting explicitly expects someone past early career. Only these count: the mid-level rule below; the role itself is called senior, staff, principal, or lead; mentoring or leading other engineers is part of the job; setting the technical direction of a team; a founding hire; a "proven", "strong", or "extensive" track record; deep or expert knowledge of a field; a research record or publications.
- These do NOT make a role experienced: a record of strong work that can be shown through academic work, research projects, or internships (that wording invites students and new grads), owning features or a system, taking part in or leading code reviews, "experience with X" or "experience building X in production", general problem-solving skills, and template lines a company puts on every posting (for example "we need an experienced engineer like you").
- Title words like new grad, junior, associate, entry, early career, graduate, I, or II are strong signs of entry, and they win over general praise in the text.
- "Proven" or "strong" only counts when it describes a track record of results, for example "proven track record of shipping large systems" or "strong experience leading projects". Phrases about attitude or learning, such as "proven ability to learn" or "strong desire to grow", do not count.
- Marketing words in the body ("talented", "world-class", "rockstar") and a stray "Sr." in a company blurb are not level signs.
- When one posting covers several levels ("Associate or Experienced", "Level 2 or 3", "Engineer I/II"), answer for the lowest one.
- Mid-level is experienced too, even though it only asks for 2 years. Answer experienced when the posting requires at least 2 years of work in a specialized area, such as distributed systems, large-scale infrastructure, or trading systems. Also when it requires at least 2 years of any kind together with "extensive" experience or a track record of delivering systems.
- These are still entry: 2 years of general software work or of a common language or tool, a range that starts below 2 ("0-2 years", "1-3 years"), 1 year or less, and any title with junior, associate, new grad, early career, I, or II.
- Except for the mid-level rule above, when stated years and the wording disagree, trust the years.

degree: the lowest degree the posting requires.
- bachelors_or_less: a bachelor's degree, any degree, or no degree mentioned. Also when a master's or PhD is only preferred, or is one option next to a bachelor's path.
- masters: a master's degree is required and no bachelor's-only path is offered.
- phd: a PhD is required and no bachelor's or master's path is offered.

clearance_quote: copy, word for word and in full, the one line that says whether the candidate must already hold a security clearance or can get one after being hired. This is usually a line in the requirements list, or a status field like "Security Clearance Status". Do not pick a field that only names the clearance type or level (for example "Clearance Type: Secret") when another line says whether it is needed already. Skip lines under optional sections. Use "" if no clearance is mentioned.

internship: true if this is an internship or co-op, false otherwise.

work: the main kind of work, judged from the day-to-day duties, not the title.
- First decide whether building software is a main part of the job: designing, writing, or changing code, models, data pipelines, or infrastructure automation. If the duties never mention any of these, do not pick backend_fullstack, general_software, embedded, ai_ml, data_infra, forward_deployed, or quant_dev. Words like "automation", "systems", "controls", "technical solutions", or "application design" do not mean software by themselves.
- If the posting has almost no duties but the title is a software job, such as software engineer or developer, treat it as building software.
- backend_fullstack: backend, full stack, APIs, web or cloud applications.
- general_software: general software development where the posting doesn't say more (design, code, test, integrate software).
- embedded: embedded, real-time, avionics, firmware, device or defense system software development. Diagnostic, driver, firmware, or other low-level system software that the job designs and writes is embedded, even when it is used for bring-up, manufacturing, or failure analysis. Software for test stations, test equipment, or instrument control is test, not embedded.
- ai_ml: AI or ML engineering, applied AI, agents, data science that builds models.
- data_infra: data engineering, data pipelines, platform or infrastructure engineering, DevOps, SRE. Also computer systems work: GPU or compute cluster architecture, bring-up, and performance, and distributed systems, when the job also builds tools, automation, or software for them.
- forward_deployed: forward deployed or customer-embedded software engineering.
- quant_dev: quant developer or trading systems software.
- test: testing, validation, QA, or software whose main job is testing other products, such as test equipment or test automation. Software that runs a manufacturing or production line (data collection, calibration, monitoring, hardware control) is software, not test.
- systems_analysis: systems engineering in the requirements sense: requirements, trade studies, interface specifications, mission or performance analysis, trajectory design, and system-level design where little of the job is writing code. Work on computer systems (servers, GPU clusters, datacenters, distributed systems) is not systems_analysis.
- When the main output is production software, flight software, or software tools, it is software even on an analysis or GNC team: building analysis tools and pipelines, or implementing tracking, state estimation, guidance, or simulation algorithms as C++ or Python code counts as general_software.
- When code is mainly a tool for design and analysis, it is systems_analysis: control, dynamics, trajectory, or GNC design and analysis done mainly in MATLAB or Simulink, or a role whose required qualifications ask for control systems, orbital mechanics, or classical dynamics experience.
- hardware: hardware, RF, electrical, mechanical, lab work. Also controls and industrial automation engineering for plants, factories, power, or water: control panels, PLC, DCS, SCADA, or HMI setup, commissioning, and site or factory acceptance tests, even when it includes configuring or programming that equipment.
- cybersecurity: security itself is the main subject of the job. This covers security engineering, detection and response, threat hunting, penetration testing, vulnerability or malware analysis, security operations, and writing software or tools meant for cyber defense or cyber offense. It does not cover normal software work that touches security: login, identity, access, privacy, or fraud features of a product, writing secure code, or needing a security clearance. Those jobs keep their own kind of work.
- frontend_mobile: mostly frontend UI or mobile apps.
- it_or_support: IT, networks, system administration, help desk, support, configuration management, and datacenter, facility, or hardware fleet operations with on-call incident response, even when it includes scripting or automation. Also jobs that are mostly resolving trouble tickets, production support, or installing and configuring existing applications, even when the title says software engineer and some coding is listed. A software job that builds new features and also fixes bugs or shares on-call duty is not it_or_support.
- business: business or data analysis, reporting, consulting, sales, marketing, communications, project or program work, and compliance, audit, or governance programs.
- When the required experience is in a non-software field (marketing, communications, sales, compliance, audit, or governance), it is business, even when the job builds automations, agents, or integrations for that team.