## graphify

This project has a knowledge graph at graphify-out/ with god nodes, community structure, and cross-file relationships.

For every task that asks about, changes, tests, reviews, or otherwise operates on this repository, consult graphify before inspecting source files or making a plan. Use the installed graphify skill or instructions before doing anything else. This applies even when the user does not type `/graphify`.

Do not invoke graphify for unrelated general conversation that does not depend on this repository.

Rules:
- For codebase questions and repository tasks, first run `graphify query "<the user's request>"` when graphify-out/graph.json exists. Use `graphify path "<A>" "<B>"` for relationships and `graphify explain "<concept>"` for focused concepts. These return a scoped subgraph, usually much smaller than GRAPH_REPORT.md or raw grep output.
- Treat graphify's result as project context, not as a substitute for verifying the actual source. Follow graphify with targeted source inspection and tests when needed.
- Dirty graphify-out/ files are expected after hooks or incremental updates; dirty graph files are not a reason to skip graphify. Only skip graphify if the task is about stale or incorrect graph output, or the user explicitly says not to use it.
- If graphify-out/wiki/index.md exists, use it for broad navigation instead of raw source browsing.
- Read graphify-out/GRAPH_REPORT.md only for broad architecture review or when query/path/explain do not surface enough context.
- After modifying code, run `graphify update .` to keep the graph current (AST-only, no API cost).

## vibe-wise

When the user types `/vibe-wise` or `/learn`, activate the installed vibe-wise skill.
Follow the interactive checkpoint workflow using `ask_question` and track learner progress in `.vibe-wise/`.

