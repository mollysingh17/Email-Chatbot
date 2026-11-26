import os
from dotenv import load_dotenv
from notion_client import Client
from notion_client.helpers import collect_paginated_api

load_dotenv()
notion = Client(auth=os.getenv("NOTION_TOKEN"))
database_id = os.getenv("NOTION_DATABASE_ID")

database = notion.databases.retrieve(database_id=database_id)
data_source_id = database["data_sources"][0]["id"]
print("Connected to:", "".join(t["plain_text"] for t in database["title"]))

schema = notion.data_sources.retrieve(data_source_id=data_source_id)
print("\nColumns:")
for name, prop in schema["properties"].items():
    print(f"  {name}  ({prop['type']})")
    if prop["type"] in ("status", "select"):
        options = [o["name"] for o in prop[prop["type"]]["options"]]
        print("     options:", options)


def read_cell(prop):
    t = prop["type"]
    value = prop[t]
    if value is None:
        return ""
    if t in ("title", "rich_text"):
        return "".join(part["plain_text"] for part in value)
    if t in ("status", "select"):
        return value["name"]
    if t == "multi_select":
        return ", ".join(o["name"] for o in value)
    if t == "date":
        return value["start"]
    if t in ("number", "email", "url", "phone_number", "checkbox"):
        return str(value)
    return f"<{t}>"


rows = collect_paginated_api(notion.data_sources.query, data_source_id=data_source_id)
print(f"\n{len(rows)} rows:")
for row in rows:
    p = row["properties"]
    print(" ", read_cell(p["Company Name"]), "|",
          read_cell(p["Status"]), "|",
          read_cell(p["Role / Position"]))