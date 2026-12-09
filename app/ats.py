from urllib.parse import urlparse

# Host suffix -> job source. Each has a reader in search.py.
ATS_HOSTS = {
    "myworkdayjobs.com": "workday",
    "greenhouse.io": "greenhouse",
    "lever.co": "lever",
    "ashbyhq.com": "ashby",
    "smartrecruiters.com": "smartrecruiters",
    "recruitee.com": "recruitee",
    "amazon.jobs": "amazon",
    "jobs.apple.com": "apple",
    "careers.google.com": "google",
}


def detect_ats(url: str) -> str:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if host in ("google.com", "www.google.com") and parsed.path.startswith("/about/careers"):
        return "google"
    if (host == "oraclecloud.com" or host.endswith(".oraclecloud.com")) and (
        "candidateexperience" in parsed.path.lower() or ".fa." in host
    ):
        return "oracle"
    for suffix, name in ATS_HOSTS.items():
        if host == suffix or host.endswith("." + suffix):
            return name
    return "custom"
