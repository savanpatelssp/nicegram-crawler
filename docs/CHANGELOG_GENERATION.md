# Changelog generation

The release changelog command uses AI analyses already stored for events detected between a known previous and current release. It does not invent commit-to-release membership from package names or release dates. If there are no evidence-linked claims, it stores an `INSUFFICIENT_EVIDENCE` attempt and refuses publication.

Each report contains four Markdown views:

- User-friendly changes
- Technical changes
- Security observations and a separate confirmed-vulnerability-fix section
- Developer details

The JSON view contains the release range, evidence-linked claims, evidence references, the four Markdown views, and an evidence-sufficiency flag. Claims with no evidence are excluded from report output and counted as unpublished. The report summary is computed from linked claim counts rather than copied from a free-form model summary. Each claim displays its confidence and verification status.

Only categories with evidence-linked claims are rendered in general changelog views. A security report states when the collected evidence does not establish a confirmed vulnerability fix. A binary digest change alone is not a user-facing feature, fix, security change, or performance improvement.

```bash
nicegram-crawler ai analyze EVENT_ID
nicegram-crawler ai changelog 1.64.0 --view user-friendly
nicegram-crawler ai changelog 1.64.0 --view technical --output technical.md
nicegram-crawler ai changelog 1.64.0 --view security --output security.md
nicegram-crawler ai changelog 1.64.0 --view developer --output developer.md
nicegram-crawler ai changelog 1.64.0 --json --output report.json
```

Generated reports are retained in `changelog_reports` and linked to the current and previous releases. Current AI configuration is unset, and no actual AI report has been generated. The available 1.64.0 release API metadata is not by itself enough to produce a meaningful changelog; at least one interval of source changes must be collected and analyzed.
