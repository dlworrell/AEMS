# Agent skills

`skills/` holds unmodified copies of the skills in
[dlworrell/agent-skills](https://github.com/dlworrell/agent-skills), so that
any AI agent working in this repository can use them. Codex, GitHub Copilot
and Capy read this folder. Claude Code gets the same skills from a plugin.

- **Source commit:** `6364aea440981f724eb6b41360bbb1bc2237b1bc`
- **Licence:** MIT ([skills/LICENSE](skills/LICENSE)), except `iterate-pr`,
  which is Apache-2.0 ([its licence](skills/iterate-pr/LICENSE)).
- **Permission:** Catylist ADR-0023, Agent Skills in Governed Repositories.

## Authority

Skills are working advice, not policy. The Catylist Code of Conduct, Catylist
ADRs, AES standards and this repository's own ADRs and documentation win
wherever a skill differs. A skill never permits an agent to merge, approve,
rewrite history, delete or publish.

## Upstream wording

The copies keep their upstream text, which was written for the plugin they come
from. "This repo" in a skill means `dlworrell/agent-skills`. The plugin manifest,
the personas in `agents/` (such as `../../agents/accessibility-auditor.md`) and
the slash commands (such as `/ship`, `/build`, `/review` and `/test`) are not
here. Read them
[at the source commit](https://github.com/dlworrell/agent-skills/tree/6364aea440981f724eb6b41360bbb1bc2237b1bc),
or do that step yourself.

## Updating

Do not edit the copies here. Change the skill in dlworrell/agent-skills, then
replace the whole `skills/` folder from one commit and update the source
commit above. The tests of the skills run there. So does the check that keeps
the files in the `references/shared/` folders identical, because each skill has
its own copy of the ones it uses.

To check for drift, from the top of this repository:

```sh
source=$(mktemp -d)
git clone https://github.com/dlworrell/agent-skills "$source"
git -C "$source" checkout 6364aea440981f724eb6b41360bbb1bc2237b1bc
diff -r "$source/skills" .agents/skills
```

The only expected difference is `LICENSE`, copied from that repository's root.
