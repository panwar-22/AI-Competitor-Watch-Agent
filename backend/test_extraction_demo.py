
import asyncio

from app.extraction.url_resolver import resolve_url
from app.extraction.article_extractor import extract_article


async def main():
    url = "https://openai.com/index/meet-skydive/"

    resolved = await resolve_url(url)

    print("\nResolved URL:", resolved)

    content = await extract_article(resolved)

    if content:
        print("\nExtraction successful!")
        print("Extracted characters:", len(content))
        print("\nPreview:")
        print(content[:500])
    else:
        print("\nNo article content extracted.")


if __name__ == "__main__":
    asyncio.run(main())
