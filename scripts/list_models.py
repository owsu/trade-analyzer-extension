from __future__ import annotations

import argparse
import os

from dotenv import load_dotenv


load_dotenv()


def main() -> None:
    parser = argparse.ArgumentParser(description="List Gemini models available to your API key")
    parser.add_argument(
        "--contains",
        default="",
        help="Only show model names containing this text (case-insensitive)",
    )
    args = parser.parse_args()

    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is missing from your environment/.env file")

    try:
        from google import genai
    except ImportError as exc:
        raise RuntimeError(
            "google-genai is not installed. Run: pip install google-genai"
        ) from exc

    client = genai.Client(api_key=api_key)
    needle = args.contains.lower().strip()

    count = 0
    for model in client.models.list():
        name = model.name
        if needle and needle not in name.lower():
            continue
        print(name)
        count += 1

    print(f"\n{count} model(s) shown")


if __name__ == "__main__":
    main()
