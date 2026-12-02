"""tdd-ask: ask the single-agent baseline one question from the command line.

    uv run tdd-ask "How many graffiti requests did Austin 311 get in 2025?"
    uv run tdd-ask --system multi_agent "..."
    uv run tdd-ask --json --warehouse data/warehouse_eval.duckdb "..."

Eval runners call this as a separate process, like a user would (CLAUDE.md rule 3), and
choose the warehouse with --warehouse. Without it, the API's usual warehouse is used.
"""

import json
import logging
import sys
from pathlib import Path
from typing import Annotated

import typer

from tdd_api import config
from tdd_api.baseline import DEFAULT_MODEL, MAX_CALLS, BaselineAgent
from tdd_api.llm import ChatClient, ModelRef
from tdd_api.multi_agent import MultiAgentSystem
from tdd_api.warehouse import Warehouse

SYSTEMS = ("baseline", "multi_agent")

app = typer.Typer(add_completion=False)


@app.command()
def main(
    question: Annotated[str, typer.Argument(help="The question, in plain English")],
    model: Annotated[str, typer.Option(help="<provider>:<model id>")] = DEFAULT_MODEL,
    warehouse: Annotated[Path | None, typer.Option(help="Warehouse file or folder")] = None,
    system: Annotated[str, typer.Option(help="baseline | multi_agent")] = "baseline",
    max_calls: Annotated[int, typer.Option(help="Baseline model-call budget")] = MAX_CALLS,
    as_json: Annotated[bool, typer.Option("--json", help="Print the full trace as JSON")] = False,
    verbose: Annotated[bool, typer.Option("--verbose", "-v")] = False,
) -> None:
    logging.basicConfig(
        level=logging.INFO if verbose else logging.WARNING,
        stream=sys.stderr,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    root = config.repo_root()
    if root is None:
        raise typer.BadParameter("run from a checkout of the repo (needs data/definitions.md)")
    if system not in SYSTEMS:
        raise typer.BadParameter(f"--system must be one of {', '.join(SYSTEMS)}")
    config.load_dotenv()
    ref = ModelRef.parse(model)
    wh = Warehouse(warehouse or config.warehouse_path())
    try:
        if system == "multi_agent":
            multi = MultiAgentSystem(lambda: ChatClient(ref), wh, root, model=str(ref))
            trace = multi.ask(question)
        else:
            with ChatClient(ref) as client:
                trace = BaselineAgent(client, wh, root, max_calls=max_calls).ask(question)
    finally:
        wh.close()
    if as_json:
        typer.echo(json.dumps(trace.to_dict(), default=str))
        return
    a = trace.answer
    typer.echo(f"[{a.status}] {a.summary}")
    if a.columns:
        typer.echo(" | ".join(a.columns))
        for row in a.rows:
            typer.echo(" | ".join(str(v) for v in row))
    for c in a.caveats:
        typer.echo(f"- {c}")
    typer.echo(
        f"({trace.calls} model calls, {trace.sql_calls} queries, {trace.seconds}s"
        f"{', error: ' + trace.error if trace.error else ''})",
        err=True,
    )


if __name__ == "__main__":
    app()
