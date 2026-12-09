from concurrent.futures import ThreadPoolExecutor
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright


def _fetch_html_in_thread(url: str) -> str:
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        page = browser.new_page()
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(5000)
        html = page.content()
        browser.close()
    return html


def get_bs_html(url: str) -> BeautifulSoup:
    with ThreadPoolExecutor(max_workers=1) as executor:
        html = executor.submit(_fetch_html_in_thread, url).result()

    if "Just a moment..." in html:
        raise Exception(f"Cloudflare challenge still active on {url}")

    return BeautifulSoup(html, "lxml")