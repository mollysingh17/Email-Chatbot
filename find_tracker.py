import os
from dotenv import load_dotenv
from notion_client import Client

load_dotenv()
notion = Client(auth=os.getenv("NOTION_TOKEN"))

for r in notion.search()["results"]:
    if r["object"] == "data_source":
        name = "".join(t["plain_text"] for t in r["title"])
        print("TABLE:", name, "| database id:", r["parent"].get("database_id"))