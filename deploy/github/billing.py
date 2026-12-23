"""Owner-only, read-only reconciliation. Only encrypted output leaves the runner."""
import base64
import json
import os
import re
import subprocess
import tempfile
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import build_opener, HTTPRedirectHandler, Request


class Unavailable(Exception):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def get(path, key, query):
    url = "https://api.openai.com/v1/" + path + "?" + urlencode(query, doseq=True)
    req = Request(url, headers={"Authorization": "Bearer " + key})
    try:
        with build_opener(NoRedirect).open(req, timeout=30) as resp:
            return resp.headers["openai-project"] if path == "models" else json.load(resp)
    except HTTPError as exc:
        raise Unavailable(exc.code) from None


def identify(read, project, key):
    query = {"limit": 100}
    matches = set()
    for _ in range(20):
        page = read(f"organization/projects/{project}/api_keys", query)
        for row in page["data"]:
            parts = re.split(r"\.{3,}|…|\*{3,}", row.get("redacted_value") or "")
            if (len(parts) == 2 and len(parts[1]) >= 3 and key.startswith(parts[0])
                    and key.endswith(parts[1])):
                matches.add(row["id"])
        if not page.get("has_more"):
            return next(iter(matches)) if len(matches) == 1 else None
        query["after"] = page["last_id"]
    raise Unavailable("pagination")


def buckets(read, path, query, project, identity):
    rows = []
    for _ in range(100):
        page = read(path, query)
        for bucket in page["data"]:
            for item in bucket["results"]:
                if item.get("project_id") != project:
                    if not item.get("project_id"):
                        raise Unavailable("missing project")
                    continue
                kid = item.get("api_key_id")
                row = dict(day=bucket["start_time"], ours=(kid == identity if kid and identity else None))
                for field in ("line_item", "model", "service_tier", "input_tokens", "input_cached_tokens",
                              "output_tokens", "num_model_requests", "amount", "list_amount"):
                    if field in item:
                        row[field] = item[field]
                rows.append(row)
        if not page.get("has_more"):
            return rows
        query["page"] = page["next_page"]
    raise Unavailable("pagination")


def collect(read, project, key, start, end):
    report = dict(start=start, end=end, errors={})
    try:
        identity = identify(read, project, key)
    except Unavailable as exc:
        report["errors"]["keys"] = exc.args[0]
        identity = None
    report["matched"] = bool(identity)
    for name, endpoint, group in (("costs", "costs", "line_item"), ("usage", "usage/completions", "model")):
        keyed = ["project_id", "api_key_id", group]
        options = [keyed, ["project_id", group], ["project_id"]]
        if name == "usage":
            options.insert(0, [*keyed, "service_tier"])
        for groups in options:
            query = dict(start_time=start, end_time=end, bucket_width="1d",
                         project_ids=[project], group_by=groups, limit=7)
            try:
                report[name] = buckets(read, "organization/" + endpoint, query, project, identity)
                report[name + "_groups"] = groups
                break
            except Unavailable as exc:
                if exc.args[0] != 400 or len(groups) == 1:
                    report["errors"][name] = exc.args[0]
                    break
    return report


def seal(report, certificate):
    with tempfile.NamedTemporaryFile() as public:
        public.write(base64.b64decode(certificate, validate=True))
        public.flush()
        result = subprocess.run(["openssl", "cms", "-encrypt", "-binary", "-aes-256-cbc",
                                 "-outform", "DER", public.name], check=True,
                                input=json.dumps(report).encode(), capture_output=True)
    return base64.b64encode(result.stdout).decode()


def main():
    key = os.environ.pop("PROJECT_KEY").strip()
    admin = os.environ.pop("BILLING_KEY").strip()
    end = int(time.time())
    start = end // 86400 * 86400 - 6 * 86400
    project = get("models", key, {})
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", project or ""):
        raise SystemExit("Missing project scope")
    report = collect(lambda path, query: get(path, admin, query), project, key, start, end)
    encrypted = seal(report, os.environ["PUBLIC_CERT"])
    for i in range(0, len(encrypted), 2048):
        print("SEALED-BILLING " + encrypted[i:i+2048])
    if report["errors"]:
        raise SystemExit("Incomplete report. See encrypted diagnostics.")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit("Billing check unavailable") from None
