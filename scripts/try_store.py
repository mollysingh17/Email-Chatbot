from tracker.notion_store import list_applications, status_options, update_status

print("Status options:", status_options())

apps = list_applications()
print(len(apps), "applications")

test = next(a for a in apps if a["company"] == "TEST CO")
print("Before:", test["status"])

update_status(test["id"], "Round 1")

after = next(a for a in list_applications() if a["id"] == test["id"])
print("After:", after["status"])