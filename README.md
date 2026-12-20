# release-platform-registry

Skill registry for the agentic platform, as plain files in git (D15: our own file format stays
the stable interface, whatever registry software sits behind it). Owned by `platform-foundation`.

| Path | Purpose |
|---|---|
| `skills/<stage>/skill.yaml` | One skill per Hold Desk stage: metadata, ToolGrant (allowed MCP tools), model route name, output contract, guardrails |
| `skills/<stage>/prompt.md` | The prompt pack for that stage |
| `skills/<stage>/examples.yaml` | Golden cases against the mock ERP seed data |
| `stages.yaml` | Stage list; a stage is live only when `enabled` and a skill exists |
| `tools.yaml` | Catalogue of MCP tools a skill may be granted (mirrors `release-hold-desk-mcp`) |
| `scripts/validate.py` | The checks CI runs |

The **credit** and **pricing** stages are live. Inventory, compliance and shipping are listed and disabled;
adding one means adding `skills/<stage>/` and flipping `enabled`.

## Rules the validator enforces

- A skill can only use tools it is granted, and every granted tool must exist in `tools.yaml`.
- No tool may be a release tool, and `humanApprovalRequired` must stay `true`: agents recommend, people release.
- Skills name a model *route* (resolved by LiteLLM), never a vendor model id.
- Versions are `x.y.z`; an enabled stage must have a matching skill; golden-case outcomes must be valid.

## Develop

```
python3 -m pip install pyyaml==6.0.3
python3 scripts/validate.py .
python3 -m unittest discover -s tests
```
