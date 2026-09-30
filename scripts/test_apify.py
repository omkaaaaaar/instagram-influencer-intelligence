import os

from dotenv import load_dotenv
from apify_client import ApifyClient


load_dotenv()

api_token = os.getenv("APIFY_API_TOKEN")

if not api_token:
    raise ValueError("APIFY_API_TOKEN is missing from .env")


client = ApifyClient(api_token)

user = client.user().get()

print("Apify connection successful!")
print(f"Username: {user.username}")
print(f"User ID: {user.id}")

