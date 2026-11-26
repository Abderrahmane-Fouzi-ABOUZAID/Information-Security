import csv
import json
from datetime import datetime, timezone
from pathlib import Path
from statistics import median
from urllib.parse import urlsplit

import tldextract
from playwright.sync_api import Error, sync_playwright

# Replace these examples with five websites you regularly use.
REGULAR_URLS = [
    "https://www.netflix.com/",
    "https://www.youtube.com/",
    "https://en.wikipedia.org/",
    "https://github.com/",
    "https://www.reddit.com/",
]

# Comparison websites from Tranco list 947P2.
TRANCO_URLS = [
    "https://www.sciencefocus.com/",
    "https://mymodernmet.com/",
    "https://99percentinvisible.org/",
    "https://publicdomainreview.org/",
    "https://uncrate.com/",
]

HEADLESS = True
WAIT_MS = 5000
CONTEXT = {"locale": "en-US", "viewport": {"width": 1280, "height": 720}}
CATEGORIES = (
    "Advertising",
    "Analytics",
    "Social",
    "FingerprintingInvasive",
    "FingerprintingGeneral",
)

# Use the two lists downloaded for Mission 2.
cache = Path.home() / ".cache" / "tp-grc"
extract_domain = tldextract.TLDExtract(
    suffix_list_urls=(), cache_dir=None, include_psl_private_domains=True
)


def site_domain(url):
    parts = extract_domain(url)
    return parts.top_domain_under_public_suffix or parts.fqdn or parts.domain


# Step 1: Select sites and look up their ranks.
sites = [("regular", url) for url in REGULAR_URLS]
sites += [("tranco", url) for url in TRANCO_URLS]
domains = {site_domain(url) for _, url in sites}

if len(REGULAR_URLS) != 5 or len(domains) != 10:
    raise SystemExit("Choose five regular sites and ten distinct domains in total.")

with (cache / "tranco-947P2.csv").open(encoding="utf-8", newline="") as file:
    ranks = {
        domain: int(rank)
        for rank, domain in csv.reader(file)
        if domain in domains
    }

categories = json.loads(
    (cache / "disconnect-7a9e2be.json").read_text(encoding="utf-8")
)
tracker_domains = {
    domain.lower().rstrip(".")
    for category in CATEGORIES
    for entry in categories["categories"][category]
    for service in entry.values()
    for listed_domains in service.values()
    if isinstance(listed_domains, list)
    for domain in listed_domains
}

# Each run gets its own folder beside starter.py.
stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
output = Path(__file__).resolve().parent / "mission2" / stamp
output.mkdir(parents=True)
rows = []

with sync_playwright() as p:
    browser = p.chromium.launch(headless=HEADLESS)
    settings = {
        "chromium_version": browser.version,
        "headless": HEADLESS,
        **CONTEXT,
        "wait_until": "domcontentloaded",
        "wait_after_ready_ms": WAIT_MS,
        "tranco_list": "947P2",
        "disconnect_commit": "7a9e2be53189b8273f6929977ec92e0f5ae993b6",
        "disconnect_categories": CATEGORIES,
    }
    (output / "settings.json").write_text(
        json.dumps(settings, indent=2), encoding="utf-8"
    )

    for group, url in sites:
        measured = datetime.now(timezone.utc).isoformat()
        requests = []

        def record_request(request):
            if request.url.startswith(("http://", "https://")):
                requests.append({"url": request.url, "method": request.method})

        # Start each site with a fresh browser context.
        context = browser.new_context(**CONTEXT)
        context.on("request", record_request)
        page = context.new_page()
        response = None
        error = ""

        try:
            response = page.goto(url, wait_until="domcontentloaded")
            page.wait_for_timeout(WAIT_MS)
        except Error as exc:
            error = str(exc).splitlines()[0]

        final_url = page.url
        domain = site_domain(url)
        first_party = domain
        if final_url.startswith(("http://", "https://")):
            first_party = site_domain(final_url)

        cookie_snapshot = context.cookies()
        cookies_sampled_at = datetime.now(timezone.utc)
        context.close()

        # Step 2: Classify HTTP requests and count Disconnect matches.
        third_party_domains = set()
        third_party_count = 0

        for request in requests:
            request_domain = site_domain(request["url"])
            request["party"] = "first-party"

            if request_domain != first_party:
                request["party"] = "third-party"
                third_party_count += 1
                third_party_domains.add(request_domain)

            host = (urlsplit(request["url"]).hostname or "").rstrip(".")
            request["tracker_match"] = any(
                host == listed or host.endswith("." + listed)
                for listed in tracker_domains
            )

        # Step 3: Classify stored cookies and measure remaining lifetimes.
        cookies = []
        first_party_cookie_count = 0
        persistent_lifetimes = []

        for cookie in cookie_snapshot:
            expiry = cookie["expires"]
            is_session = expiry == -1
            cookie_domain = site_domain(cookie["domain"].lstrip("."))
            is_first_party = cookie_domain == first_party

            if is_first_party:
                first_party_cookie_count += 1

            expires_utc = None
            if not is_session:
                expires_utc = datetime.fromtimestamp(expiry, timezone.utc).isoformat()
                remaining = max(0, expiry - cookies_sampled_at.timestamp())
                persistent_lifetimes.append(remaining)

            cookies.append({
                "name": cookie["name"],
                "domain": cookie["domain"],
                "party": "first-party" if is_first_party else "third-party",
                "type": "session" if is_session else "persistent",
                "expires_utc": expires_utc,
            })

        row = {
            "group": group,
            "domain": domain,
            "tranco_rank": ranks.get(domain),
            "measured_utc": measured,
            "website": url,
            "final_url": final_url,
            "http_status": response.status if response else None,
            "navigation_error": error,
            "total_requests": len(requests),
            "first_party_requests": len(requests) - third_party_count,
            "third_party_requests": third_party_count,
            "distinct_third_party_domains": len(third_party_domains),
            "tracker_matches": sum(request["tracker_match"] for request in requests),
            "cookies_sampled_utc": cookies_sampled_at.isoformat(),
            "total_cookies": len(cookies),
            "first_party_cookies": first_party_cookie_count,
            "third_party_cookies": len(cookies) - first_party_cookie_count,
            "session_cookies": len(cookies) - len(persistent_lifetimes),
            "persistent_cookies": len(persistent_lifetimes),
            "median_remaining_lifetime_seconds": (
                round(median(persistent_lifetimes), 2) if persistent_lifetimes else None
            ),
            "max_remaining_lifetime_seconds": (
                round(max(persistent_lifetimes), 2) if persistent_lifetimes else None
            ),
        }
        rows.append(row)

        evidence = {
            **row,
            "third_party_domains": sorted(third_party_domains),
            "requests": requests,
            "cookies": cookies,
        }
        (output / f"{domain}.json").write_text(
            json.dumps(evidence, indent=2), encoding="utf-8"
        )

    browser.close()

with (output / "summary.csv").open("w", encoding="utf-8", newline="") as file:
    writer = csv.DictWriter(file, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)

print(f"Saved {len(rows)} site results to {output / 'summary.csv'}")
