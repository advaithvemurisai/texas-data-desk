"""tdd-ask: ask the single-agent baseline one question from the command line.

    uv run tdd-ask "How many graffiti requests did Austin 311 get in 2025?"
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
from tdd_api.warehouse import Warehouse

app = typer.Typer(add_completion=False)


@app.command()
def main(
    question: Annotated[str, typer.Argument(help="The question, in plain English")],
    model: Annotated[str, typer.Option(help="<provider>:<model id>")] = DEFAULT_MODEL,
    warehouse: Annotated[Path | None, typer.Option(help="Warehouse file or folder")] = None,
    max_calls: Annotated[int, typer.Option(help="Model-call budget")] = MAX_CALLS,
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
    config.load_dotenv()
    wh = Warehouse(warehouse or config.warehouse_path())
    try:
        with ChatClient(ModelRef.parse(model)) as client:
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
