"""Prints the API contract. The frontend generates its types from this (npm run api:types)."""

import json

from app.main import app

if __name__ == "__main__":
    print(json.dumps(app.openapi(), indent=2))
