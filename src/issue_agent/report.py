"""Rendering an AgentResult as a Markdown report / issue comment."""

PROJECT_URL = "https://github.com/sahariya-divyansh/issue-fix-agent"

_STATUS = {
    "fixed": "Suggested fix",
    "no_fix": "Analysis (no code change proposed)",
    "no_answer": "Analysis (incomplete)",
    "max_steps": "Investigation stopped (step limit reached)",
}


def _args(step):
    a = step.arguments
    if step.tool == "read_file":
        rng = f" lines {a.get('start_line')}-{a.get('end_line', '')}" if a.get("start_line") else ""
        return f"`{a.get('path')}`{rng}"
    if step.tool == "search_code":
        return f"`{a.get('pattern')}`" + (f" in `{a['path_glob']}`" if a.get("path_glob") else "")
    if step.tool == "list_files":
        return f"`{a.get('pattern')}`"
    if step.tool == "propose_fix":
        if step.result_preview.startswith("error"):
            reason = step.result_preview.removeprefix("error: ").split(". ")[0]
            return f"(rejected: {reason})"
        return "(accepted)"
    return ""


def render(result, title: str = "", ref: str = "", base: str = "") -> str:
    head = _STATUS.get(result.status, result.status)
    lines = [f"### {head}" + (f" for {ref}: {title}" if ref else "")]
    lines.append("")
    if result.summary:
        lines += [f"**Summary.** {result.summary}", ""]
    if result.root_cause:
        lines += [f"**Root cause.** {result.root_cause}", ""]

    meta = []
    if result.confidence:
        meta.append(f"**Confidence:** {result.confidence}")
    if result.patch:
        target = f" to `{base}`" if base else ""
        meta.append(f"**Patch check:** applies cleanly{target} (`git apply --check`)")
    if meta:
        lines += [" · ".join(meta), ""]

    if result.patch:
        n = len(result.files_changed)
        lines += [f"<details open><summary>Proposed patch ({n} file{'s' if n != 1 else ''}: "
                  f"{', '.join(result.files_changed)})</summary>", "", "```diff", result.patch.rstrip(), "```",
                  "", "</details>", ""]
    if result.testing_notes:
        lines += [f"**How to verify.** {result.testing_notes}", ""]

    if result.steps:
        lines += [f"<details><summary>Investigation ({len(result.steps)} tool calls)</summary>", ""]
        for s in result.steps:
            lines.append(f"{s.n}. {s.tool} {_args(s)}".rstrip())
        lines += ["", "</details>", ""]

    lines += ["---", f"*Automated suggestion from [issue-fix-agent]({PROJECT_URL})"
                     + (f" using `{result.model}`" if result.model else "")
                     + ". Please review before merging.*"]
    return "\n".join(lines)
