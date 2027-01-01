import os
from dotenv import load_dotenv
from notion_client import Client
from notion_client.helpers import collect_paginated_api

load_dotenv()
notion = Client(auth=os.getenv("NOTION_TOKEN"))
database_id = os.getenv("NOTION_DATABASE_ID")
_data_source_id = None


def get_data_source_id():
    global _data_source_id
    if _data_source_id is None:
        database = notion.databases.retrieve(database_id=database_id)
        _data_source_id = database["data_sources"][0]["id"]
    return _data_source_id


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
    return str(value)


def list_applications():
    rows = collect_paginated_api(notion.data_sources.query, data_source_id=get_data_source_id())
    apps = []
    for row in rows:
        p = row["properties"]
        company = read_cell(p["Company Name"]).strip()
        if not company:
            continue
        apps.append({
            "id": row["id"],
            "company": company,
            "role": read_cell(p["Role / Position"]).strip(),
            "status": read_cell(p["Status"]),
            "date_applied": read_cell(p["Date Applied"]),
        })
    return apps


def status_options():
    schema = notion.data_sources.retrieve(data_source_id=get_data_source_id())
    return [o["name"] for o in schema["properties"]["Status"]["select"]["options"]]


def update_status(page_id, new_status):
    if new_status not in status_options():
        raise ValueError(f"'{new_status}' is not a Status option in Notion")
    notion.pages.update(page_id=page_id, properties={"Status": {"select": {"name": new_status}}})


def create_application(company, role, status, date_applied=None, location=None):
    if status not in status_options():
        raise ValueError(f"'{status}' is not a Status option in Notion")
    properties = {
        "Company Name": {"title": [{"text": {"content": company}}]},
        "Role / Position": {"rich_text": [{"text": {"content": role}}]},
        "Status": {"select": {"name": status}},
    }
    if date_applied:
        properties["Date Applied"] = {"date": {"start": date_applied}}
    if location:
        properties["Location"] = {"rich_text": [{"text": {"content": location}}]}
    page = notion.pages.create(parent={"type": "data_source_id", "data_source_id": get_data_source_id()},
                               properties=properties)
    return page["id"]


def remove_application(page_id):
    notion.pages.update(page_id=page_id, in_trash=True)