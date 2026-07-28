#!/usr/bin/env python3
#
# Copyright 2026, The Android Open Source Project
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

from dataclasses import dataclass
from datetime import datetime
import itertools
import json
import os
import re
import subprocess
import sys
from typing import Iterator, Sequence, TypedDict
import urllib.parse

SCRIPT_DIR = os.path.dirname(os.path.realpath(__file__))
ENSURE_FILE = os.path.join(SCRIPT_DIR, "cipd_client.ensure")

INFRA_REPO_URL = "https://chromium.googlesource.com/a/infra/infra"
LUCI_REPO_URL = "https://chromium.googlesource.com/a/infra/luci/luci-go"


@dataclass(frozen=True)
class CommitInfo:
  commit_hash: str
  summary: str
  old_luci: str | None = None
  new_luci: str | None = None


class GitilesAuthor(TypedDict, total=False):
  name: str
  email: str
  time: str


class GitilesTreeDiff(TypedDict, total=False):
  type: str
  old_id: str
  new_id: str
  old_path: str
  new_path: str


class GitilesCommit(TypedDict, total=False):
  commit: str
  tree: str
  parents: list[str]
  author: GitilesAuthor
  committer: GitilesAuthor
  message: str
  tree_diff: list[GitilesTreeDiff]


class GitilesJsonResponse(TypedDict, total=False):
  log: list[GitilesCommit]
  next: str
  repo: str
  url: str
  revision: str
  path: str


def fetch_json(url: str) -> GitilesJsonResponse:
  parsed = urllib.parse.urlparse(url)
  query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
  query["format"] = ["JSON"]
  parsed = parsed._replace(query=urllib.parse.urlencode(query, doseq=True))

  res = subprocess.run(
      ["gob-curl", "-s", urllib.parse.urlunparse(parsed)],
      stdout=subprocess.PIPE,
      stderr=subprocess.PIPE,
      text=True,
  )
  if res.returncode != 0:
    raise RuntimeError(
        f"gob-curl failed for {url} (exit code {res.returncode}):"
        f" {res.stderr.strip()}"
    )

  content = res.stdout
  if not content.startswith(")]}'") and not content.startswith("{"):
    raise RuntimeError(
        f"Gitiles returned non-JSON response ({content.strip()[:100]}) for"
        f" {url}"
    )
  if content.startswith(")]}'"):
    content = re.sub(r"^\)]}'\s*", "", content)
  return json.loads(content)


def format_commit_summary(message: str) -> str:
  lines = message.split("\n")
  subject = lines[0]
  date_lines = [l for l in lines if re.match(r"^\d{4}-\d{2}-\d{2}", l.strip())]
  if date_lines:
    return f"{subject}\n...\n" + "\n".join(date_lines) + "\n..."
  return message


def format_commit_date(time_str: str) -> str:
  if not time_str:
    return "????-??-??"
  dt = datetime.strptime(time_str, "%a %b %d %H:%M:%S %Y")
  return dt.strftime("%Y-%m-%d")


def format_author_email(email: str) -> str:
  if "@" in email:
    return email.split("@")[0] + "@"
  return f"{email}@" if email else "unknown@"


def get_current_revision(ensure_file_path: str) -> str:
  with open(ensure_file_path, "r") as f:
    content = f.read()
  match = re.search(r"git_revision:([0-9a-fA-F]+)", content)
  if not match:
    raise RuntimeError(f"Could not find git_revision in {ensure_file_path}")
  return match.group(1)


def fetch_log(url: str) -> Iterator[GitilesCommit]:
  """Generator yielding GitilesCommit entries across paginated Gitiles log pages."""
  current_url: str = url
  while True:
    data = fetch_json(current_url)
    log = data.get("log")
    if not log:
      break
    for c in log:
      yield c

    next_token = data.get("next")
    if not next_token:
      break

    parsed = urllib.parse.urlparse(current_url)
    query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
    query["s"] = [next_token]
    parsed = parsed._replace(query=urllib.parse.urlencode(query, doseq=True))
    current_url = urllib.parse.urlunparse(parsed)


def stream_infra_commits(ensure_commit: str) -> Iterator[CommitInfo]:
  """Generator yielding CommitInfo for infra.git commits updating luci."""
  base_url = f"{INFRA_REPO_URL}/+log/{ensure_commit}..refs/heads/main"
  parsed = urllib.parse.urlparse(base_url)
  parsed = parsed._replace(query=urllib.parse.urlencode({"name-status": "1"}))
  url: str = urllib.parse.urlunparse(parsed)

  for c in fetch_log(url):
    msg = c.get("message", "")
    tree_diff = c.get("tree_diff", [])
    old_luci = None
    new_luci = None
    for d in tree_diff:
      if (
          d.get("old_path") == "go/src/go.chromium.org/luci"
          or d.get("new_path") == "go/src/go.chromium.org/luci"
      ):
        old_luci = d.get("old_id")
        new_luci = d.get("new_id")
        break
    if "luci-go" in msg.lower() or "go/src/go.chromium.org/luci" in msg:
      yield CommitInfo(
          c.get("commit", ""),
          format_commit_summary(msg),
          old_luci,
          new_luci,
      )


def select_commit(arg_commit: str | None, commits: Sequence[CommitInfo]) -> str:
  if arg_commit:
    return arg_commit

  if not commits:
    sys.stderr.write("No newer commits found in infra.git updating luci.\n")
    sys.exit(1)

  sys.stderr.write("Recent commits in infra.git updating luci:\n\n")
  for idx, info in enumerate(commits[:5]):
    sys.stderr.write(f"[{idx + 1}] {info.commit_hash[:12]}\n{info.summary}\n\n")

  if sys.stdin.isatty():
    sys.stderr.write("Select a commit number or hash [1]: ")
    sys.stderr.flush()
    try:
      choice = sys.stdin.readline().strip()
    except KeyboardInterrupt:
      sys.stderr.write("\nAborted during commit selection.")
      sys.exit(1)
    if choice.isdigit() and 1 <= int(choice) <= len(commits[:10]):
      return commits[int(choice) - 1].commit_hash
    elif choice:
      return choice

  return commits[0].commit_hash


def check_cipd_resolve(commit_hash: str) -> bool:
  for platform in ("linux-amd64", "mac-amd64"):
    res = subprocess.run(
        [
            "cipd",
            "resolve",
            f"infra/tools/cipd/{platform}",
            "-version",
            f"git_revision:{commit_hash}",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    if res.returncode != 0:
      return False
  return True


def find_nearest_fully_built(
    selected_commit: str, commits: Sequence[CommitInfo]
) -> CommitInfo:
  start_idx = None
  for idx, info in enumerate(commits):
    if info.commit_hash.startswith(
        selected_commit
    ) or selected_commit.startswith(info.commit_hash):
      start_idx = idx
      break

  if start_idx is not None:
    candidates = [commits[i] for i in range(start_idx, -1, -1)]
  else:
    candidates = [CommitInfo(selected_commit, "")]

  for candidate in candidates:
    commit_hash = candidate.commit_hash
    print(f"Testing commit: {commit_hash[:12]}...")
    if check_cipd_resolve(commit_hash):
      return candidate
    print(
        f"Warning: Commit {commit_hash[:12]} missing linux-amd64 or mac-amd64"
        " packages. Advancing towards HEAD..."
    )

  newer_commits = list(stream_infra_commits(selected_commit))
  for info in reversed(newer_commits):
    commit_hash = info.commit_hash
    print(f"Testing commit: {commit_hash[:12]}...")
    if check_cipd_resolve(commit_hash):
      return info
    print(
        f"Warning: Commit {commit_hash[:12]} missing linux-amd64 or mac-amd64"
        " packages. Advancing towards HEAD..."
    )

  sys.stderr.write(
      "No commit found with prebuilt packages for linux-amd64 and mac-amd64.\n"
  )
  sys.exit(1)


def get_luci_gitlink(infra_commit: str) -> str | None:
  url = f"{INFRA_REPO_URL}/+/{infra_commit}/go/src/go.chromium.org/luci"
  data = fetch_json(url)
  return data.get("revision") if data else None


def generate_changelog(
    ensure_infra_commit: str, matched_info: CommitInfo
) -> None:
  matched_commit_hash = matched_info.commit_hash
  matched_luci = matched_info.new_luci
  ensure_luci = get_luci_gitlink(ensure_infra_commit)

  if not matched_luci and matched_commit_hash:
    matched_luci = get_luci_gitlink(matched_commit_hash)

  if not ensure_luci or not matched_luci:
    return

  if ensure_luci == matched_luci:
    print(
        f"\nChangelog: No changes in luci-go (submodule at {matched_luci[:12]})"
    )
    return

  gitiles_url = f"{LUCI_REPO_URL}/+log/{ensure_luci[:20]}..{matched_luci[:20]}"
  cipd_commits = list(fetch_log(gitiles_url + "/cipd"))

  print("\n-----")
  print("Changes to cipd:")
  if not cipd_commits:
    print("  (No commits modified cipd/ directory in luci-go)")
  else:
    for c in cipd_commits:
      author = c.get("author", {})
      time_str = author.get("time", "")
      date_str = format_commit_date(time_str)
      email = author.get("email", "")
      author_str = format_author_email(email)
      first_line = c.get("message", "").split("\n")[0]
      print(f"{date_str} - {author_str} - {first_line}")

  print(f"\nFull log: {gitiles_url}")
  print("-----\n")


def update_ensure_file(ensure_file_path: str, commit_hash: str) -> None:
  with open(ensure_file_path, "r") as f:
    content = f.read()

  new_content = re.sub(
      r"git_revision:[0-9a-fA-F]+", f"git_revision:{commit_hash}", content
  )

  with open(ensure_file_path, "w") as f:
    f.write(new_content)


def main() -> None:
  arg_commit = sys.argv[1] if len(sys.argv) > 1 else None
  ensure_commit = get_current_revision(ENSURE_FILE)

  if arg_commit:
    selected_commit = arg_commit
    commits: list[CommitInfo] = []
  else:
    commits = list(itertools.islice(stream_infra_commits(ensure_commit), 10))
    selected_commit = select_commit(None, commits)

  matched_info = find_nearest_fully_built(selected_commit, commits)
  matched_commit = matched_info.commit_hash

  print(f"\nMatched commit: {matched_commit}")
  if ensure_commit != matched_commit:
    generate_changelog(ensure_commit, matched_info)

  if matched_commit != selected_commit and not matched_commit.startswith(
      selected_commit
  ):
    print(
        f"\nWarning: Selected commit ({selected_commit[:12]}) differs from"
        f" matched commit ({matched_commit[:12]})."
    )
    if sys.stdin.isatty():
      sys.stdout.write(
          f"Do you want to proceed with matched commit {matched_commit[:12]}?"
          " [y/N]: "
      )
      sys.stdout.flush()
      confirm = sys.stdin.readline().strip().lower()
      if confirm not in ("y", "yes"):
        print("Aborted.")
        sys.exit(1)

  print(f"\nUpdating CIPD to commit: {matched_commit}")
  update_ensure_file(ENSURE_FILE, matched_commit)

  print("Resolving cipd ensure file...")
  subprocess.run(
      ["cipd", "ensure-file-resolve", "-ensure-file", ENSURE_FILE], check=True
  )

  print("Exporting cipd binaries...")
  subprocess.run(
      ["cipd", "export", "-root", SCRIPT_DIR, "-ensure-file", ENSURE_FILE],
      check=True,
  )

  print("Successfully updated CIPD binaries.")


if __name__ == "__main__":
  main()
