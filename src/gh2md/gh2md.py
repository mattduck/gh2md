#!/usr/bin/env python
# coding: utf-8
import argparse
import datetime
import logging
import os
import pprint
import sys
import time
from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse, urlunparse

import requests
from dateutil.parser import parse as dateutil_parse

from . import templates_markdown, __version__

ENV_GITHUB_TOKEN = "GITHUB_ACCESS_TOKEN"
ENV_GITHUB_API_URL = "GITHUB_API_URL"
GITHUB_ACCESS_TOKEN_PATHS = [
    os.path.expanduser(os.path.join("~", ".config", "gh2md", "token")),
    os.path.expanduser(os.path.join("~", ".github-token")),
]

DESCRIPTION = """Export Github repository issues, pull requests and comments to markdown files:
https://github.com/mattduck/gh2md

Example: gh2md mattduck/gh2md my_issues.md

Credentials are resolved in the following order:

- A `{token}` environment variable.
- An API token stored in ~/.config/gh2md/token or ~/.github-token.

You can override the GitHub API endpoint by setting the `{api_url}` environment
variable. This defaults to "https://api.github.com/graphql".

To access private repositories, you'll need a token with the full "repo" oauth
scope.

By default, all issues and pull requests will be fetched. You can disable these
using the --no... flags, eg. --no-closed-prs, or --no-prs.
""".format(
    token=ENV_GITHUB_TOKEN, api_url=ENV_GITHUB_API_URL
)

logformat = "[%(asctime)s] [%(levelname)s] %(msg)s"
logging.basicConfig(level=logging.INFO, format=logformat)
logger = logging.getLogger(__name__)


@dataclass
class GithubComment:
    """
    Represents a comment on an issue or PR.
    """

    user_login: str
    user_url: str
    user_avatar_url: str
    created_at: datetime.datetime
    url: str
    body: str


@dataclass
class GithubIssue:
    """
    Represents an Issue or PR. The old Github API used to treat these as a
    single type of object, so initially I'm keeping it that way as we port
    this code to use GraphQL. It might make sense to separate out later.
    """

    user_login: str
    user_url: str
    user_avatar_url: str
    pull_request: bool
    state: str
    body: str
    comments: List[GithubComment]
    number: int
    label_names: List[str]
    title: str
    created_at: datetime.datetime
    url: str


@dataclass
class GithubRepo:
    """
    Root object representing a repo.
    """

    full_name: str
    url: str
    issues: List[GithubIssue]


def parse_args(args):
    parser = argparse.ArgumentParser(
        description=DESCRIPTION,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "repo",
        help='Github repo to export, in format "owner/repo_name".',
        type=str,
        action="store",
    )
    parser.add_argument(
        "output_path",
        help="Path to write exported issues.",
        type=str,
        action="store",
    )
    parser.add_argument(
        "--multiple-files",
        help="Instead of one file, treat the given path as a directory, and create one file per issue, using a format '{created_at}.{issue_number}.{issue_type}.{issue_state}{file_extension}'.",
        action="store_true",
        dest="use_multiple_files",
    )
    parser.add_argument(
        "-I",
        "--idempotent",
        help="Remove non-deterministic values like timestamps. Two runs of gh2md will always produce the same result, as long as the Github data has not changed.",
        action="store_true",
        dest="is_idempotent",
    )
    parser.add_argument(
        "--idempotent-paths",
        help="With --multiple-files, write output files to issues/1.md, pull/2.md, ...",
        action="store_true",
        dest="is_idempotent_paths",
    )
    parser.add_argument(
        "--no-prs",
        help="Don't include pull requests in the export.",
        action="store_false",
        dest="include_prs",
    )
    parser.add_argument(
        "--no-closed-prs",
        help="Don't include closed pull requests in the export.",
        action="store_false",
        dest="include_closed_prs",
    )
    parser.add_argument(
        "--no-issues",
        help="Don't include issues in the export.",
        action="store_false",
        dest="include_issues",
    )
    parser.add_argument(
        "--no-closed-issues",
        help="Don't include closed issues in the export.",
        action="store_false",
        dest="include_closed_issues",
    )
    parser.add_argument(
        "--file-extension",
        help="File extension for output files. Default is '.md'.",
        default=".md",
        type=str,
        action="store",
        dest="file_extension",
    )
    parser.add_argument(
        "-n",
        "--number",
        help="Only fetch a single issue or pull request by number.",
        type=int,
        default=None,
        dest="single_item_number",
    )
    parser.add_argument(
        "--version", action="version", version="gh2md {}".format(__version__)
    )
    return parser.parse_args()


@dataclass
class GithubAPI:
    """
    Handles GraphQL API queries.
    """

    token: str = None
    per_page: int = 100

    _REPO_QUERY = """
        query(
          $owner: String!
          $repo: String!
          $issuePerPage: Int!
          $issueNextPageCursor: String
          $pullRequestPerPage: Int!
          $pullRequestNextPageCursor: String
          $issueStates: [IssueState!]
          $pullRequestStates: [PullRequestState!]
        ) {
          rateLimit {
            limit
            cost
            remaining
            resetAt
          }
          repository(owner: $owner, name: $repo) {
            nameWithOwner
            url
            issues(
              first: $issuePerPage
              after: $issueNextPageCursor
              filterBy: { states: $issueStates }
              orderBy: { field: CREATED_AT, direction: DESC }
            ) {
              totalCount
              pageInfo {
                endCursor
                hasNextPage
              }
              nodes {
                id
                number
                url
                title
                body
                state
                createdAt
                author {
                  login
                  url
                  avatarUrl
                }
                labels(first: $issuePerPage) {
                  nodes {
                    name
                    url
                  }
                }
                comments(first: $issuePerPage) {
                  totalCount
                  pageInfo {
                    endCursor
                    hasNextPage
                  }
                  nodes {
                    body
                    createdAt
                    url
                    author {
                      login
                      url
                      avatarUrl
                    }
                  }
                }
              }
            }
            pullRequests(
              first: $pullRequestPerPage
              after: $pullRequestNextPageCursor
              states: $pullRequestStates
              orderBy: { field: CREATED_AT, direction: DESC }
            ) {
              totalCount
              pageInfo {
                endCursor
                hasNextPage
              }
              nodes {
                id
                number
                url
                title
                body
                state
                createdAt
                author {
                  login
                  url
                  avatarUrl
                }
                labels(first: $pullRequestPerPage) {
                  nodes {
                    name
                    url
                  }
                }
                comments(first: $pullRequestPerPage) {
                  totalCount
                  pageInfo {
                    endCursor
                    hasNextPage
                  }
                  nodes {
                    body
                    createdAt
                    url
                    author {
                      login
                      url
                      avatarUrl
                    }
                  }
                }
              }
            }
          }
        }
    """

    _NODE_COMMENT_QUERY = """
        query($perPage: Int!, $id: ID!, $commentCursor: String!) {
          rateLimit {
            limit
            cost
            remaining
            resetAt
          }
          node(id: $id) {
            ... on Issue {
              comments(first: $perPage, after: $commentCursor) {
                totalCount
                pageInfo {
                  endCursor
                  hasNextPage
                }
                nodes {
                  body
                  createdAt
                  url
                  author {
                    login
                    url
                    avatarUrl
                  }
                }
              }
            }
            ... on PullRequest {
              comments(first: $perPage, after: $commentCursor) {
                totalCount
                pageInfo {
                  endCursor
                  hasNextPage
                }
                nodes {
                  body
                  createdAt
                  url
                  author {
                    login
                    url
                    avatarUrl
                  }
                }
              }
            }
          }
        }
    """

    _SINGLE_ITEM_QUERY = """
        query(
          $owner: String!
          $repo: String!
          $number: Int!
          $perPage: Int!
        ) {
          rateLimit {
            limit
            cost
            remaining
            resetAt
          }
          repository(owner: $owner, name: $repo) {
            nameWithOwner
            url
            issueOrPullRequest(number: $number) {
              __typename
              ... on Issue {
                id
                number
                url
                title
                body
                state
                createdAt
                author {
                  login
                  url
                  avatarUrl
                }
                labels(first: $perPage) {
                  nodes {
                    name
                    url
                  }
                }
                comments(first: $perPage) {
                  totalCount
                  pageInfo {
                    endCursor
                    hasNextPage
                  }
                  nodes {
                    body
                    createdAt
                    url
                    author {
                      login
                      url
                      avatarUrl
                    }
                  }
                }
              }
              ... on PullRequest {
                id
                number
                url
                title
                body
                state
                createdAt
                author {
                  login
                  url
                  avatarUrl
                }
                labels(first: $perPage) {
                  nodes {
                    name
                    url
                  }
                }
                comments(first: $perPage) {
                  totalCount
                  pageInfo {
                    endCursor
                    hasNextPage
                  }
                  nodes {
                    body
                    createdAt
                    url
                    author {
                      login
                      url
                      avatarUrl
                    }
                  }
                }
              }
            }
          }
        }
    """

    def __post_init__(self):
        self._session = None  # Requests session
        self._total_pages_fetched = 0
        self._endpoint = get_environment_endpoint()
        if not self.token:
            print(
                "No Github access token found, exiting. Use gh2md --help so see options for providing a token."
            )
            sys.exit(1)

        # For testing
        per_page_override = os.environ.get("_GH2MD_PER_PAGE_OVERRIDE", None)
        if per_page_override:
            self.per_page = int(per_page_override)

    def _request_session(self) -> requests.Session:
        if not self._session:
            self._session = requests.Session()
            self._session.headers.update({"Authorization": "token " + self.token})
        return self._session

    def _post(
        self, json: Dict[str, Any], headers: Optional[Dict[str, Any]] = None
    ) -> Tuple[Dict[str, Any], bool]:
        """
        Make a graphql request and handle errors/retries.
        """
        if headers is None:
            headers = {}
        err = False
        for attempt in range(1, 3):
            try:
                resp = self._request_session().post(
                    self._endpoint, json=json, headers=headers
                )
                resp.raise_for_status()
                err = False
                self._total_pages_fetched += 1
                break
            except (
                Exception
            ):  # Could catch cases that aren't retryable, but I don't think it's too annoying
                err = True
                logger.warning(
                    f"Exception response from request attempt {attempt}", exc_info=True
                )
                time.sleep(3)

        if err:
            decoded = {}
            logger.error("Request failed multiple retries, returning empty data")
        else:
            decoded = resp.json()
            rl = decoded.get("data", {}).get("rateLimit")
            if rl:
                logger.info(
                    f"Rate limit info after request: limit={rl['limit']}, cost={rl['cost']}, remaining={rl['remaining']}, resetAt={rl['resetAt']}"
                )

            errors = decoded.get("errors")
            if errors:
                err = True
                logger.error(f"Found GraphQL errors in response data: {errors}")

        return decoded, err

    def _fetch_repo(
        self,
        owner: str,
        repo: str,
        include_issues: bool,
        include_closed_issues: bool,
        include_prs: bool,
        include_closed_prs: bool,
    ) -> Dict[str, Any]:
        """
        Makes the appropriate number of requests to retrieve all the requested
        issues and PRs.

        Any additional comments beyond the first page in each issue/PR have to
        be fetched separately and merged with the results at the end. This is
        because they live underneath the issue/PR with their own respective
        pagination.
        """

        variables = {
            "owner": owner,
            "repo": repo,
        }
        if include_issues:
            variables["issuePerPage"] = self.per_page
            if not include_closed_issues:
                variables["issueStates"] = ["OPEN"]
        else:
            variables["issuePerPage"] = 0

        if include_prs:
            variables["pullRequestPerPage"] = self.per_page
            if not include_closed_prs:
                variables["pullRequestStates"] = ["OPEN"]
        else:
            variables["pullRequestPerPage"] = 0

        issue_cursor, has_issue_page = None, True
        pr_cursor, has_pr_page = None, True
        success_responses = []
        was_interrupted = False
        while has_issue_page or has_pr_page:
            try:
                # Make the request
                if issue_cursor:
                    variables["issueNextPageCursor"] = issue_cursor
                if pr_cursor:
                    variables["pullRequestNextPageCursor"] = pr_cursor
                data, err = self._post(
                    json={"query": self._REPO_QUERY, "variables": variables}
                )
                if err:
                    break
                else:
                    success_responses.append(data)

                    issues = data["data"]["repository"]["issues"]
                    if issues["nodes"]:
                        issue_cursor = issues["pageInfo"]["endCursor"]
                        has_issue_page = issues["pageInfo"]["hasNextPage"]
                    else:
                        issue_cursor, has_issue_page = None, False

                    prs = data["data"]["repository"]["pullRequests"]
                    if prs["nodes"]:
                        pr_cursor = prs["pageInfo"]["endCursor"]
                        has_pr_page = prs["pageInfo"]["hasNextPage"]
                    else:
                        pr_cursor, has_pr_page = None, False

                    logger.info(
                        f"Fetched repo page. total_requests_made={self._total_pages_fetched}, repo_issue_count={issues['totalCount']}, repo_pr_count={prs['totalCount']} issue_cursor={issue_cursor or '-'} pr_cursor={pr_cursor or '-'}"
                    )
            except (SystemExit, KeyboardInterrupt):
                logger.warning("Interrupted, will convert retrieved data and exit")
                was_interrupted = True
                break

        # Merge all the pages (including comments) into one big response object
        # by extending the list of nodes in the first page. This makes it easier
        # for the rest of the code to deal with it rather than passing around
        # one page at a time. The size of the response data is small enough that
        # memory shouldn't be a concern.
        merged_pages = success_responses[0] if success_responses else {}
        for page in success_responses[1:]:
            merged_pages["data"]["repository"]["issues"]["nodes"].extend(
                page["data"]["repository"]["issues"]["nodes"]
            )
            merged_pages["data"]["repository"]["pullRequests"]["nodes"].extend(
                page["data"]["repository"]["pullRequests"]["nodes"]
            )
        if not was_interrupted:
            self._fetch_and_merge_comments(merged_pages)
        return merged_pages

    def _fetch_single_item(self, owner: str, repo: str, number: int) -> Dict[str, Any]:
        """
        Fetch a single issue or pull request by number using issueOrPullRequest.
        """
        variables = {
            "owner": owner,
            "repo": repo,
            "number": number,
            "perPage": self.per_page,
        }
        data, err = self._post(
            json={"query": self._SINGLE_ITEM_QUERY, "variables": variables}
        )
        node = data.get("data", {}).get("repository", {}).get("issueOrPullRequest")
        if node is None:
            raise ValueError(
                f"Issue or pull request #{number} not found in {owner}/{repo}"
            )
        if err:
            raise RuntimeError(f"Failed to fetch item #{number} from {owner}/{repo}")
        return data

    def fetch_and_decode_single_item(self, repo_name: str, number: int) -> GithubRepo:
        """
        Fetch a single issue or PR by number and return it as a GithubRepo.
        """
        logger.info(f"Initiating fetch for single item #{number} in repo: {repo_name}")
        if repo_name.count("/") != 1:
            raise ValueError(f"Repo name is not of the form owner/repo: {repo_name}")
        owner, repo = repo_name.split("/")
        response = self._fetch_single_item(owner, repo, number)

        repo_data = response["data"]["repository"]
        node = repo_data["issueOrPullRequest"]
        is_pull_request = node["__typename"] == "PullRequest"

        # Handle comment pagination on this single node
        if node["comments"]["pageInfo"]["hasNextPage"]:
            has_page = True
            comment_cursor = node["comments"]["pageInfo"]["endCursor"]
            while has_page:
                try:
                    variables = {
                        "id": node["id"],
                        "perPage": self.per_page,
                        "commentCursor": comment_cursor,
                    }
                    data, err = self._post(
                        json={"query": self._NODE_COMMENT_QUERY, "variables": variables}
                    )
                    if err:
                        break
                    comments = data["data"]["node"]["comments"]
                    if comments["nodes"]:
                        comment_cursor = comments["pageInfo"]["endCursor"]
                        has_page = comments["pageInfo"]["hasNextPage"]
                    else:
                        comment_cursor, has_page = None, False
                    logger.info(
                        f"Fetched page for additional comments. total_requests_made={self._total_pages_fetched}, issue_comment_count={comments['totalCount']}, comment_cusor={comment_cursor}"
                    )
                    node["comments"]["nodes"].extend(comments["nodes"])
                except (SystemExit, KeyboardInterrupt):
                    logger.warning("Interrupted, will convert retrieved data and exit")
                    break

        issue = self._parse_issue_or_pull_request(node, is_pull_request=is_pull_request)
        return GithubRepo(
            full_name=repo_data["nameWithOwner"],
            url=repo_data["url"],
            issues=[issue],
        )

    def _fetch_and_merge_comments(self, merged_pages: Dict[str, Any]) -> None:
        """
        For any issues/PRs that are found to have an additional page of comments
        available, fetch the comments and merge them with the original data.
        """
        if not merged_pages.get("data"):
            return

        all_nodes = (
            merged_pages["data"]["repository"]["issues"]["nodes"]
            + merged_pages["data"]["repository"]["pullRequests"]["nodes"]
        )

        for original_node in all_nodes:
            if not original_node["comments"]["pageInfo"]["hasNextPage"]:
                continue

            has_page, comment_cursor = (
                True,
                original_node["comments"]["pageInfo"]["endCursor"],
            )
            while has_page:
                try:
                    variables = {
                        "id": original_node["id"],
                        "perPage": self.per_page,
                        "commentCursor": comment_cursor,
                    }
                    data, err = self._post(
                        json={"query": self._NODE_COMMENT_QUERY, "variables": variables}
                    )
                    if err:
                        break
                    else:
                        comments = data["data"]["node"]["comments"]
                        if comments["nodes"]:
                            comment_cursor = comments["pageInfo"]["endCursor"]
                            has_page = comments["pageInfo"]["hasNextPage"]
                        else:
                            comment_cursor, has_page = None, False

                        logger.info(
                            f"Fetched page for additional comments. total_requests_made={self._total_pages_fetched}, issue_comment_count={comments['totalCount']}, comment_cusor={comment_cursor}"
                        )

                        # Merge these comments to the original data
                        original_node["comments"]["nodes"].extend(comments["nodes"])

                except (SystemExit, KeyboardInterrupt):
                    logger.warning("Interrupted, will convert retrieved data and exit")
                    break

    def fetch_and_decode_repository(
        self,
        repo_name: str,
        include_issues: bool,
        include_prs: bool,
        include_closed_issues: bool,
        include_closed_prs: bool,
    ) -> GithubRepo:
        """
        Entry point for fetching a repo.
        """
        logger.info(f"Initiating fetch for repo: {repo_name}")
        if repo_name.count("/") != 1:
            raise ValueError(f"Repo name is not of the form owner/repo: {repo_name}")
        owner, repo = repo_name.split("/")
        response = self._fetch_repo(
            owner=owner,
            repo=repo,
            include_issues=include_issues,
            include_prs=include_prs,
            include_closed_issues=include_closed_issues,
            include_closed_prs=include_closed_prs,
        )

        try:
            repo_data = response["data"]["repository"]
        except KeyError:
            logger.error("Repository data missing in response, can't proceed")
            raise

        issues = []
        prs = []
        for i in repo_data["issues"]["nodes"]:
            try:
                issues.append(
                    self._parse_issue_or_pull_request(i, is_pull_request=False)
                )
            except Exception:
                logger.warning(f"Error parsing issue, skipping: {i}", exc_info=True)

        for pr in repo_data["pullRequests"]["nodes"]:
            try:
                prs.append(self._parse_issue_or_pull_request(pr, is_pull_request=True))
            except Exception:
                logger.warning(
                    f"Error parsing pull request, skipping: {pr}", exc_info=True
                )

        return GithubRepo(
            full_name=repo_data["nameWithOwner"],
            url=repo_data["url"],
            # We have to sort in application code because these are separate
            # objects in the GraphQL API.
            issues=sorted(issues + prs, key=lambda x: x.number, reverse=True),
        )

    def _parse_issue_or_pull_request(
        self, issue_or_pr: Dict[str, Any], is_pull_request: bool
    ) -> GithubIssue:
        i = issue_or_pr
        comments = []
        for c in i["comments"]["nodes"]:
            try:
                comments.append(
                    GithubComment(
                        created_at=dateutil_parse(c["createdAt"]),
                        body=c["body"],
                        user_login=(
                            c["author"]["login"] if c.get("author") else "(unknown)"
                        ),
                        user_url=c["author"]["url"] if c.get("author") else "(unknown)",
                        user_avatar_url=(
                            c["author"]["avatarUrl"] if c.get("author") else "(unknown)"
                        ),
                        url=c["url"],
                    )
                )
            except Exception:
                logger.warning(f"Error parsing comment, skipping: {c}", exc_info=True)
        return GithubIssue(
            pull_request=is_pull_request,
            user_login=i["author"]["login"] if i.get("author") else "(unknown)",
            user_url=i["author"]["url"] if i.get("author") else "(unknown)",
            user_avatar_url=(
                i["author"]["avatarUrl"] if i.get("author") else "(unknown)"
            ),
            state=i["state"].lower(),
            body=i["body"],
            number=i["number"],
            title=i["title"],
            created_at=dateutil_parse(i["createdAt"]),
            url=i["url"],
            label_names=[node["name"] for node in i["labels"]["nodes"]],
            comments=comments,
        )


def export_issues_to_markdown_file(
    repo: GithubRepo,
    output_path: str,
    use_multiple_files: bool,
    is_idempotent: bool,
    is_idempotent_paths: bool,
    file_extension: str = ".md",
) -> None:
    """
    Given a GithubRepo type contained already-fetched data, convert it to markdown.
    """
    formatted_issues = {}
    for issue in repo.issues:
        try:
            slug, formatted_issue = format_issue_to_markdown(issue)
        except Exception:
            logger.info(
                "Couldn't process issue due to exceptions, skipping", exc_info=True
            )
            continue
        else:
            formatted_issues[slug] = formatted_issue

    if len(formatted_issues.keys()) == 0:
        if use_multiple_files:
            logger.info(f"No issues processed, cleaning up directory: {output_path}")
            os.rmdir(output_path)
        else:
            logger.info("No issues processed, exiting without writing to file")
        return None

    if is_idempotent:
        datestring = ""
    else:
        datestring = " Generated on {}.".format(
            datetime.datetime.now().strftime("%Y.%m.%d at %H:%M:%S")
        )

    if use_multiple_files:
        # Write one file per issue
        metadata_footnote = templates_markdown.ISSUE_FILE_FOOTNOTE.format(
            repo_name=repo.full_name,
            repo_url=repo.url,
            datestring=datestring,
        )
        for issue_slug, formatted_issue in formatted_issues.items():
            issue_file_markdown = "\n".join([formatted_issue, metadata_footnote])
            issue_filename = f"{issue_slug}{file_extension}"
            if is_idempotent_paths:
                issue_number = int(issue_slug.split(".")[1])
                issue_slugtype = issue_slug.split(".")[2]  # "issue" or "pr"
                # use same dirs as github.com
                if issue_slugtype == "issue":
                    issue_dir = "issues"
                if issue_slugtype == "pr":
                    issue_dir = "pull"
                issue_filename = f"{issue_dir}/{issue_number}{file_extension}"
                os.makedirs(os.path.join(output_path, issue_dir), exist_ok=True)
            issue_path = os.path.join(output_path, issue_filename)
            logger.info("Writing to file: {}".format(issue_path))
            with open(issue_path, "wb") as out:
                out.write(issue_file_markdown.encode("utf-8"))
    else:
        # Write everything in one file
        full_markdown_export = templates_markdown.BASE.format(
            repo_name=repo.full_name,
            repo_url=repo.url,
            issues="\n".join(formatted_issues.values()),
            datestring=datestring,
        )
        logger.info("Writing to file: {}".format(output_path))
        with open(output_path, "wb") as out:
            out.write(full_markdown_export.encode("utf-8"))
    return None


def format_issue_to_markdown(issue: GithubIssue) -> Tuple[str, str]:
    """
    Given a Github issue, return a formatted markdown block for the issue and
    its comments.
    """
    # Process the comments for this issue
    formatted_comments = ""
    if issue.comments:
        comments = []
        for comment in issue.comments:
            # logger.info("Processing comment: {}".format(comment.url))
            this_comment = templates_markdown.COMMENT.format(
                author=comment.user_login,
                author_url=comment.user_url,
                avatar_url=comment.user_avatar_url,
                date=comment.created_at.strftime("%Y-%m-%d %H:%M"),
                url=comment.url,
                body=comment.body,
            )
            comments.append(this_comment.rstrip())

        formatted_comments += "\n\n".join(comments)

    number = str(issue.number)
    if issue.pull_request:
        number += " PR"
        slugtype = "pr"
    else:
        number += " Issue"
        slugtype = "issue"

    labels = ""
    if issue.label_names:
        labels = ", ".join(["`{}`".format(lab) for lab in issue.label_names])
        labels = "**Labels**: {}\n\n".format(labels)

    formatted_issue = templates_markdown.ISSUE.format(
        title=issue.title,
        date=issue.created_at.strftime("%Y-%m-%d %H:%M"),
        number=number,
        url=issue.url,
        author=issue.user_login,
        author_url=issue.user_url,
        avatar_url=issue.user_avatar_url,
        state=issue.state,
        body=issue.body,
        comments=formatted_comments,
        labels=labels,
    )
    slug = ".".join(
        [
            issue.created_at.strftime("%Y-%m-%d"),
            str(issue.number),
            slugtype,
            issue.state,
        ]
    )
    return slug, formatted_issue.replace("\r", "")


def get_environment_token() -> str:
    try:
        logger.info(f"Looking for token in envvar {ENV_GITHUB_TOKEN}")
        token = os.environ[ENV_GITHUB_TOKEN]
        logger.info("Using token from environment")
        return token
    except KeyError:
        for path in GITHUB_ACCESS_TOKEN_PATHS:
            logger.info(f"Looking for token in file: {path}")
            if os.path.exists(path):
                logger.info(f"Using token from file: {path}")
                with open(path, "r") as f:
                    token = f.read().strip()
                    return token


def get_environment_endpoint() -> str:
    """
    Get the GitHub API endpoint from environment variable or use default.

    Returns:
        The GitHub API endpoint URL. Defaults to "https://api.github.com/graphql"
        if no environment variable is set.
    """
    logger.info(f"Looking for api-url in envvar {ENV_GITHUB_API_URL}")
    endpoint = os.environ.get(ENV_GITHUB_API_URL, "https://api.github.com/graphql")

    if endpoint != "https://api.github.com/graphql":
        logger.info(f"Using endpoint from environment: {endpoint}")

        # Parse the URL to validate and manipulate it
        try:
            parsed = urlparse(endpoint)
        except Exception as e:
            logger.error(
                f"Invalid URL provided in {ENV_GITHUB_API_URL}: {endpoint}. Error: {e}"
            )
            sys.exit(1)

        # Validate that we have a valid URL with scheme and netloc
        if not parsed.scheme or not parsed.netloc:
            logger.error(
                f"Invalid URL provided in {ENV_GITHUB_API_URL}: {endpoint}. Must include scheme and domain."
            )
            sys.exit(1)

        path = parsed.path

        # Only auto-append /graphql for api.github.com with no path or just "/"
        if parsed.netloc == "api.github.com" and path in ("", "/"):
            path = "/graphql"

        # Strip trailing slashes from the path
        path = path.rstrip("/")

        # Reconstruct the URL
        endpoint = urlunparse(
            (
                parsed.scheme,
                parsed.netloc,
                path,
                parsed.params,
                parsed.query,
                parsed.fragment,
            )
        )

    return endpoint


def main():
    """Entry point"""
    args = parse_args(sys.argv[1:])

    if args.use_multiple_files:
        if os.path.exists(args.output_path):
            if len(os.listdir(args.output_path)):
                raise RuntimeError(
                    f"Output directory already exists and has files in it: {args.output_path}"
                )
        else:
            logger.info(f"Creating output directory: {args.output_path}")
            os.makedirs(args.output_path, exist_ok=True)

    gh = GithubAPI(token=get_environment_token())
    if args.single_item_number:
        repo = gh.fetch_and_decode_single_item(args.repo, args.single_item_number)
    else:
        repo = gh.fetch_and_decode_repository(
            args.repo,
            include_closed_prs=args.include_closed_prs,
            include_closed_issues=args.include_closed_issues,
            include_prs=args.include_prs,
            include_issues=args.include_issues,
        )

    # Log issue counts
    logger.info(f"Retrieved issues for repo: {repo.full_name}")
    counts = {
        "PRs": defaultdict(int),
        "issues": defaultdict(int),
        "total": len(repo.issues),
    }
    for issue in repo.issues:
        if issue.pull_request:
            counts["PRs"][issue.state] += 1
            counts["PRs"]["total"] += 1
        else:
            counts["issues"][issue.state] += 1
            counts["issues"]["total"] += 1
    counts["PRs"] = dict(counts["PRs"])
    counts["issues"] = dict(counts["issues"])
    logger.info(f"Retrieved issue counts: \n{pprint.pformat(counts)}")

    # Convert and save markdown
    logger.info("Converting retrieved issues to markdown")
    export_issues_to_markdown_file(
        repo=repo,
        output_path=args.output_path,
        use_multiple_files=args.use_multiple_files,
        is_idempotent=args.is_idempotent,
        is_idempotent_paths=args.is_idempotent_paths,
        file_extension=args.file_extension,
    )
    logger.info("Done.")


if __name__ == "__main__":
    sys.exit(main())
