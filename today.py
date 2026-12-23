import datetime
import hashlib
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

try:
    import requests
except ImportError:
    requests = None
from dateutil import relativedelta
from lxml import etree

# GitHub Personal Access Token (Classic: `repo`, `read:user`; or Fine-grained read access)
HEADERS = {"authorization": "token " + os.environ["ACCESS_TOKEN"]}
USER_NAME = os.environ.get("USER_NAME", "nowa277")
# GitHub account join date (used for dynamic Uptime without exposing personal birthday)
START_DATE = datetime.datetime(2026, 2, 9)
QUERY_COUNT = {
    "user_getter": 0,
    "follower_getter": 0,
    "graph_repos_stars": 0,
    "recursive_loc": 0,
    "graph_commits": 0,
    "loc_query": 0,
}
OWNER_ID = None
PANEL_COLS = 58


def format_plural(unit: int) -> str:
    return "s" if unit != 1 else ""


def daily_uptime(start_date: datetime.datetime) -> str:
    now_utc = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    diff = relativedelta.relativedelta(now_utc, start_date)
    parts = []
    if diff.years:
        parts.append(f"{diff.years} year{format_plural(diff.years)}")
    if diff.months or diff.years:
        parts.append(f"{diff.months} month{format_plural(diff.months)}")
    parts.append(f"{diff.days} day{format_plural(diff.days)}")
    anniv = " *" if (diff.months == 0 and diff.days == 0 and diff.years > 0) else ""
    return ", ".join(parts) + anniv


def fmt_human_num(n: int) -> str:
    if n >= 1_000_000_000:
        return f"{n / 1_000_000_000:.2f}B"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 10_000:
        return f"{n / 1_000:.1f}K"
    return f"{n:,}"


def query_count(funct_id: str) -> None:
    QUERY_COUNT[funct_id] += 1


def _post_graphql(payload: dict):
    if requests is not None:
        resp = requests.post("https://api.github.com/graphql", json=payload, headers=HEADERS, timeout=30)
        return resp.status_code, resp.text, (resp.json() if resp.status_code == 200 else None)
    req = urllib.request.Request(
        "https://api.github.com/graphql",
        data=json.dumps(payload).encode("utf-8"),
        headers={**HEADERS, "Content-Type": "application/json", "User-Agent": "nowa277-neofetch-readme"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            body = r.read().decode("utf-8")
            return r.status, body, json.loads(body)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", errors="ignore"), None


def simple_request(func_name: str, query: str, variables: dict):
    status, text = 0, ""
    for attempt in range(3):
        status, text, payload = _post_graphql({"query": query, "variables": variables})
        if status == 200 and payload and "errors" not in payload:
            return payload
        if attempt < 2:
            time.sleep(2 ** attempt)
    raise Exception(f"{func_name} failed with {status}: {text} {QUERY_COUNT}")


def user_getter(username: str):
    query_count("user_getter")
    query = """
    query($login: String!) {
      user(login: $login) {
        id
        createdAt
      }
    }"""
    payload = simple_request("user_getter", query, {"login": username})
    u = payload["data"]["user"]
    return {"id": u["id"]}, u["createdAt"]


def follower_getter(username: str) -> int:
    query_count("follower_getter")
    query = """
    query($login: String!) {
      user(login: $login) {
        followers { totalCount }
      }
    }"""
    payload = simple_request("follower_getter", query, {"login": username})
    return int(payload["data"]["user"]["followers"]["totalCount"])


def graph_repos_stars(count_type: str, owner_affiliation: list, cursor=None, total_stars=0):
    query_count("graph_repos_stars")
    query = """
    query ($owner_affiliation: [RepositoryAffiliation], $login: String!, $cursor: String) {
      user(login: $login) {
        repositories(first: 100, after: $cursor, ownerAffiliations: $owner_affiliation) {
          totalCount
          edges {
            node {
              ... on Repository {
                nameWithOwner
                stargazers { totalCount }
              }
            }
          }
          pageInfo { endCursor hasNextPage }
        }
      }
    }"""
    payload = simple_request(
        "graph_repos_stars",
        query,
        {"owner_affiliation": owner_affiliation, "login": USER_NAME, "cursor": cursor},
    )
    repos = payload["data"]["user"]["repositories"]
    if count_type == "repos":
        return int(repos["totalCount"])
    total_stars += sum(int(e["node"]["stargazers"]["totalCount"]) for e in repos["edges"])
    if repos["pageInfo"]["hasNextPage"]:
        return graph_repos_stars(count_type, owner_affiliation, repos["pageInfo"]["endCursor"], total_stars)
    return total_stars


def recursive_loc(owner, repo_name, data, cache_comment):
    """Iteratively fetch only commits authored by OWNER_ID via GitHub GraphQL server-side author filter."""
    query = """
    query ($repo_name: String!, $owner: String!, $owner_id: ID!, $cursor: String) {
      repository(name: $repo_name, owner: $owner) {
        defaultBranchRef {
          target {
            ... on Commit {
              history(first: 100, after: $cursor, author: { id: $owner_id }) {
                edges {
                  node {
                    deletions
                    additions
                  }
                }
                pageInfo { endCursor hasNextPage }
              }
            }
          }
        }
      }
    }"""
    addition_total = 0
    deletion_total = 0
    my_commits = 0
    cursor = None
    owner_id = OWNER_ID["id"]

    while True:
        query_count("recursive_loc")
        status, text, body = 0, "", None
        for attempt in range(3):
            status, text, body = _post_graphql(
                {
                    "query": query,
                    "variables": {
                        "repo_name": repo_name,
                        "owner": owner,
                        "owner_id": owner_id,
                        "cursor": cursor,
                    },
                }
            )
            if status == 200 and body and "errors" not in body:
                break
            if status in (502, 503, 504) and attempt < 2:
                time.sleep(2 ** attempt)
                continue
            break

        if status != 200 or not body or "errors" in body:
            force_close_file(data, cache_comment)
            if status == 403:
                raise Exception("GitHub API secondary rate limit hit; partial cache saved.")
            raise Exception(f"recursive_loc failed ({status}): {text} {QUERY_COUNT}")

        repo_obj = (body.get("data") or {}).get("repository")
        if not repo_obj or repo_obj.get("defaultBranchRef") is None:
            return (0, 0, 0)

        history = repo_obj["defaultBranchRef"]["target"]["history"]
        for edge in history["edges"]:
            node = edge["node"]
            my_commits += 1
            addition_total += int(node["additions"])
            deletion_total += int(node["deletions"])

        if not history["edges"] or not history["pageInfo"]["hasNextPage"]:
            return (addition_total, deletion_total, my_commits)
        cursor = history["pageInfo"]["endCursor"]


def loc_query(owner_affiliation, comment_size=0, force_cache=False, cursor=None, edges=None):
    if edges is None:
        edges = []
    query_count("loc_query")
    query = """
    query ($owner_affiliation: [RepositoryAffiliation], $login: String!, $cursor: String) {
      user(login: $login) {
        repositories(first: 60, after: $cursor, ownerAffiliations: $owner_affiliation) {
          edges {
            node {
              ... on Repository {
                nameWithOwner
                defaultBranchRef {
                  target {
                    ... on Commit {
                      history { totalCount }
                    }
                  }
                }
              }
            }
          }
          pageInfo { endCursor hasNextPage }
        }
      }
    }"""
    payload = simple_request(
        "loc_query",
        query,
        {"owner_affiliation": owner_affiliation, "login": USER_NAME, "cursor": cursor},
    )
    repos = payload["data"]["user"]["repositories"]
    edges = edges + repos["edges"]
    if repos["pageInfo"]["hasNextPage"]:
        return loc_query(owner_affiliation, comment_size, force_cache, repos["pageInfo"]["endCursor"], edges)
    return cache_builder(edges, comment_size, force_cache)


def cache_path() -> Path:
    Path("cache").mkdir(parents=True, exist_ok=True)
    return Path("cache") / f"{hashlib.sha256(USER_NAME.encode('utf-8')).hexdigest()}.txt"


def force_close_file(data, cache_comment):
    with cache_path().open("w", encoding="utf-8") as f:
        f.writelines(cache_comment)
        f.writelines(data)


def flush_cache(edges, filename: Path, comment_size: int):
    existing = []
    if filename.exists() and comment_size > 0:
        existing = filename.read_text(encoding="utf-8").splitlines(keepends=True)[:comment_size]
    with filename.open("w", encoding="utf-8") as f:
        f.writelines(existing)
        for edge in edges:
            h = hashlib.sha256(edge["node"]["nameWithOwner"].encode("utf-8")).hexdigest()
            f.write(f"{h} 0 0 0 0\n")


def cache_builder(edges, comment_size=7, force_cache=False):
    cached = True
    filename = cache_path()
    if not filename.exists():
        header = ["This line is a comment block. Cached per-repo SHA-256 commit & LOC counts.\n"] * comment_size
        filename.write_text("".join(header), encoding="utf-8")

    data = filename.read_text(encoding="utf-8").splitlines(keepends=True)
    if len(data) - comment_size != len(edges) or force_cache:
        cached = False
        flush_cache(edges, filename, comment_size)
        data = filename.read_text(encoding="utf-8").splitlines(keepends=True)

    cache_comment = data[:comment_size]
    data = data[comment_size:]

    for idx, edge in enumerate(edges):
        repo_hash, commit_count, *_ = data[idx].split()
        expected_hash = hashlib.sha256(edge["node"]["nameWithOwner"].encode("utf-8")).hexdigest()
        if repo_hash == expected_hash:
            branch_ref = edge["node"].get("defaultBranchRef")
            if not branch_ref or not branch_ref.get("target"):
                data[idx] = f"{repo_hash} 0 0 0 0\n"
                continue
            remote_commits = int(branch_ref["target"]["history"]["totalCount"])
            if int(commit_count) != remote_commits:
                cached = False
                owner, repo_name = edge["node"]["nameWithOwner"].split("/")
                add_t, del_t, my_c = recursive_loc(owner, repo_name, data, cache_comment)
                data[idx] = f"{repo_hash} {remote_commits} {my_c} {add_t} {del_t}\n"

    force_close_file(data, cache_comment)

    loc_add, loc_del = 0, 0
    for line in data:
        parts = line.split()
        if len(parts) >= 5:
            loc_add += int(parts[3])
            loc_del += int(parts[4])
    return [loc_add, loc_del, loc_add - loc_del, cached]


def commit_counter(comment_size: int) -> int:
    total = 0
    lines = cache_path().read_text(encoding="utf-8").splitlines()[comment_size:]
    for line in lines:
        parts = line.split()
        if len(parts) >= 3:
            total += int(parts[2])
    return total


def find_and_replace(root, element_id: str, new_text: str):
    el = root.find(f".//*[@id='{element_id}']")
    if el is not None:
        el.text = new_text


def dot_sep(n: int) -> str:
    if n <= 0:
        return ""
    if n == 1:
        return " "
    if n == 2:
        return ". "
    return " " + ("." * (n - 2)) + " "


def justify_field(root, element_id: str, new_text, available_width: int):
    if isinstance(new_text, int):
        new_text = f"{new_text:,}"
    new_text = str(new_text)
    find_and_replace(root, element_id, new_text)
    dots = dot_sep(max(1, available_width - len(new_text)))
    find_and_replace(root, f"{element_id}_dots", dots)


def load_antigravity_stats():
    p = Path("cache/antigravity_stats.json")
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def svg_overwrite(filename: str, uptime_str: str, commit_data: int, star_data: int, repo_data: int, contrib_data: int, follower_data: int, loc_data: list):
    tree = etree.parse(filename)
    root = tree.getroot()

    # Exact width budgets matching 58-column right panel:
    # ". Uptime:" = 9 chars -> available = 58 - 9 = 49
    justify_field(root, "age_data", uptime_str, PANEL_COLS - 9)

    # Repos | Stars row (left=34, mid=3, right=21 -> 58)
    # Left: ". Repos:" (8) + dots + repo_str + " {Contributed: " + contrib_str + "}"
    contrib_str = f"{contrib_data:,}"
    find_and_replace(root, "contrib_data", contrib_str)
    repo_budget = 34 - 8 - len(f" {{Contributed: {contrib_str}}}")
    justify_field(root, "repo_data", repo_data, repo_budget)
    # Right: "Stars:" (6) -> budget = 21 - 6 = 15
    justify_field(root, "star_data", star_data, 21 - 6)

    # Commits | Followers row (left=34, mid=3, right=21 -> 58)
    # Left: ". Commits:" (10) -> budget = 34 - 10 = 24
    justify_field(root, "commit_data", commit_data, 34 - 10)
    # Right: "Followers:" (10) -> budget = 21 - 10 = 11
    justify_field(root, "follower_data", follower_data, 21 - 10)

    # Lines of Code row (total 58 chars):
    # ". Lines of Code on GitHub:" (26) + dots + loc_net + " ( " + loc_add + "++, " + loc_del + "-- )"
    add_str = f"{loc_data[0]:,}"
    del_str = f"{loc_data[1]:,}"
    net_str = f"{loc_data[2]:,}"
    find_and_replace(root, "loc_add", add_str)
    find_and_replace(root, "loc_del", del_str)
    find_and_replace(root, "loc_del_dots", "")
    tail_len = len(f" ( {add_str}++, {del_str}-- )")
    loc_budget = max(len(net_str) + 1, PANEL_COLS - 26 - tail_len)
    justify_field(root, "loc_data", net_str, loc_budget)

    # Sync Antigravity telemetry from cache/antigravity_stats.json if present
    ag = load_antigravity_stats()
    if ag:
        tok_str = f"{fmt_human_num(ag['total_tokens'])} ({fmt_human_num(ag['input_tokens'])} in, {fmt_human_num(ag['output_tokens'])} out)"
        cache_str = f"{ag['cache_hit_rate']}% ({fmt_human_num(ag['cache_read_tokens'])} cached) · {fmt_human_num(ag['model_turns'])} turns"
        ext_str = f"{ag['plugins']} Plugins, {ag['mcp_servers']} MCP Servers"
        justify_field(root, "ag_tokens", tok_str, PANEL_COLS - 9)          # ". Tokens:" (9)
        justify_field(root, "ag_cache", cache_str, PANEL_COLS - 12)        # ". Cache.Hit:" (12)
        justify_field(root, "ag_sessions", f"{ag['conversations']:,}", 28 - 11)  # ". Sessions:" (11)
        justify_field(root, "ag_tools", f"{ag['tool_calls']:,}", 27 - 11)        # "Tool.Calls:" (11)
        justify_field(root, "ag_ext", ext_str, PANEL_COLS - 13)            # ". Extensions:" (13)

    tree.write(filename, encoding="utf-8", xml_declaration=True)


if __name__ == "__main__":
    print(f"Updating neofetch profile SVGs for {USER_NAME}...")
    OWNER_ID, created_at = user_getter(USER_NAME)
    start_dt = datetime.datetime.strptime(created_at[:10], "%Y-%m-%d")
    uptime_str = daily_uptime(start_dt)

    total_loc = loc_query(["OWNER", "COLLABORATOR", "ORGANIZATION_MEMBER"], comment_size=7)
    commit_data = commit_counter(7)
    star_data = graph_repos_stars("stars", ["OWNER"])
    repo_data = graph_repos_stars("repos", ["OWNER"])
    contrib_data = graph_repos_stars("repos", ["OWNER", "COLLABORATOR", "ORGANIZATION_MEMBER"])
    follower_data = follower_getter(USER_NAME)

    for svg_file in ("dark_mode.svg", "light_mode.svg"):
        svg_overwrite(svg_file, uptime_str, commit_data, star_data, repo_data, contrib_data, follower_data, total_loc)

    print(
        f"Done! Uptime={uptime_str} | Repos={repo_data} (Contributed={contrib_data}) | "
        f"Stars={star_data} | Commits={commit_data:,} | Followers={follower_data} | "
        f"LOC={total_loc[2]:,} ({total_loc[0]:,}++, {total_loc[1]:,}--) | Queries={QUERY_COUNT}"
    )
