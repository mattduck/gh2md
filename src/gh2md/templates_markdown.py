BASE = r"""Export of Github issues for [{repo_name}]({repo_url}).{datestring}

{issues}
"""

ISSUE = r"""# [\#{number}]({url}) `{state}`: {title}
{labels}
#### <img src="{avatar_url}" width="50">[{author}]({author_url}) opened issue at [{date}]({url}):

{body}

{comments}


-------------------------------------------------------------------------------
"""

COMMENT = r"""#### <img src="{avatar_url}" width="50">[{author}]({author_url}) commented at [{date}]({url}):

{body}
"""

REVIEW_COMMENT = r"""#### <img src="{avatar_url}" width="50">[{author}]({author_url}) commented on [{path} (line {line})]({url}) at [{date}]({url}):

{diff_hunk_formatted}

{body}
"""

ISSUE_FILE_FOOTNOTE = r"""

[Export of Github issue for [{repo_name}]({repo_url}).{datestring}]
"""
