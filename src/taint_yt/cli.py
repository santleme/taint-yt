from __future__ import annotations

from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from taint_yt.artifacts import ArtifactStore
from taint_yt.curator import Curator
from taint_yt.models import Modality, TaskProfile
from taint_yt.source.youtube import YouTubeSource
from taint_yt.state import RunStore
from taint_yt.task import load_task, task_fingerprint

app = typer.Typer(no_args_is_help=True, help="Curate task-specific video datasets.")
console = Console()


def _plan_for(profile: TaskProfile) -> list[tuple[str, str, str]]:
    stages = [
        ("discover_sources", "ready", "Search configured terms and interleave results fairly"),
        ("collect_metadata", "ready", "Store run-specific source metadata and duration"),
        ("collect_captions", "ready", "Collect available captions as timed retrieval evidence"),
        ("propose_intervals", "ready", "Use caption matches or sparse metadata fallback windows"),
        ("select_review_batch", "ready", "Apply batch size, per-video cap, coverage, and audit quota"),
        ("human_review", "ready", "Record positive, negative, hard-negative, and ambiguous labels"),
    ]
    modalities = set(profile.target.modalities)
    if Modality.VISUAL in modalities:
        stages.extend(
            [
                ("acquire_visual_evidence", "planned", "Acquire capped-resolution media for candidates"),
                ("scene_and_quality", "planned", "Propose shot boundaries and record quality signals"),
                ("coarse_visual_score", "planned", "Rank sampled frames against task cues"),
            ]
        )
    if Modality.ON_SCREEN_TEXT in modalities:
        stages.append(("read_on_screen_text", "planned", "Extract timestamped text from sampled frames"))
    stages.extend(
        [
            ("target_uncertainty", "planned", "Use target-model uncertainty after reviewed seed labels exist"),
            ("deduplicate_select", "planned", "Add embedding diversity and semantic deduplication"),
            ("export_dataset", "planned", "Cut clips and write a versioned Parquet manifest"),
        ]
    )
    return stages


@app.command("validate-task")
def validate_task(task_file: Path) -> None:
    """Validate a task profile and print its stable fingerprint."""
    profile = load_task(task_file)
    console.print(f"[bold green]Valid[/bold green] {profile.task_id}")
    console.print(f"Fingerprint: {task_fingerprint(profile)}")
    console.print(f"Search queries: {len(profile.search.queries)}")
    console.print(f"Target modalities: {', '.join(item.value for item in profile.target.modalities)}")


@app.command("plan")
def show_plan(task_file: Path) -> None:
    """Show the initial execution plan without starting acquisition."""
    profile = load_task(task_file)
    table = Table(title=f"Plan: {profile.task_id}")
    table.add_column("#", justify="right", style="cyan")
    table.add_column("Stage", style="bold")
    table.add_column("State")
    table.add_column("Purpose")
    for index, (stage, state, purpose) in enumerate(_plan_for(profile), start=1):
        color = "green" if state == "ready" else "dim"
        table.add_row(str(index), stage, f"[{color}]{state}[/{color}]", purpose)
    console.print(table)
    console.print(
        "\nFirst review batch: "
        f"{profile.selection.first_review_batch_size}; "
        f"per-video cap: {profile.selection.max_intervals_per_video}; "
        f"candidate audit sample: {profile.selection.random_audit_fraction:.0%}; "
        f"natural conditions: {profile.data_conditions.natural_policy}; "
        f"synthetic perturbations: "
        f"{'enabled' if profile.data_conditions.synthetic_perturbations.enabled else 'disabled'}"
    )


@app.command("init-state")
def init_state(database: Path = Path("data/state.sqlite3")) -> None:
    """Create or initialize the local SQLite run database."""
    RunStore(database).initialize()
    console.print(f"Initialized run state at [bold]{database}[/bold]")


@app.command("collect")
def collect(
    task_file: Path | None = typer.Argument(None),
    resume: str | None = typer.Option(None, "--resume", help="Resume an existing run ID."),
    database: Path = typer.Option(Path("data/state.sqlite3"), "--database"),
    artifact_root: Path = typer.Option(Path("data/artifacts"), "--artifacts"),
) -> None:
    """Discover videos, collect captions, propose intervals, and write a review packet."""
    store = RunStore(database)
    store.initialize()
    if task_file is not None:
        profile = load_task(task_file)
    elif resume is not None:
        existing = store.get_run(resume)
        if existing is None:
            raise typer.BadParameter(f"Unknown run ID: {resume}")
        profile = TaskProfile.model_validate(existing["profile"])
    else:
        raise typer.BadParameter("Provide a task YAML file or use --resume with a run ID")
    curator = Curator(
        source=YouTubeSource(),
        state=store,
        artifacts=ArtifactStore(artifact_root),
        staging_root=artifact_root / ".staging",
    )
    report = curator.run(
        profile,
        resume_run_id=resume,
        on_run_started=lambda run_id: console.print(f"Run ID: [bold]{run_id}[/bold]"),
    )
    console.print(f"Status: [bold]{report.status}[/bold]")
    console.print(
        f"Videos: {report.source_video_count} | Caption tracks: {report.caption_track_count} | "
        f"Cues: {report.caption_cue_count} | Candidate intervals: {report.candidate_count} | "
        f"Review batch: {report.review_batch_count}"
    )
    if report.review_packet_path:
        console.print(f"Review packet: [bold]{report.review_packet_path}[/bold]")
    for error in report.errors:
        console.print(
            f"[yellow]{error['stage']}[/yellow] {error['source_video_id']}: {error['error']}"
        )
    if report.status != "completed":
        raise typer.Exit(code=1)


@app.command("runs")
def list_runs(
    database: Path = typer.Option(Path("data/state.sqlite3"), "--database"),
    limit: int = typer.Option(20, "--limit"),
) -> None:
    """List recent runs so an interrupted run ID is easy to recover."""
    store = RunStore(database)
    store.initialize()
    table = Table(title="Recent runs")
    table.add_column("Run ID", style="cyan")
    table.add_column("Task", style="bold")
    table.add_column("Status")
    table.add_column("Created")
    for run in store.list_runs(limit=limit):
        table.add_row(run["run_id"], run["task_id"], run["status"], run["created_at"])
    console.print(table)


@app.command("review")
def review(
    run_id: str,
    reviewer: str | None = typer.Option(None, "--reviewer"),
    database: Path = typer.Option(Path("data/state.sqlite3"), "--database"),
    artifact_root: Path = typer.Option(Path("data/artifacts"), "--artifacts"),
) -> None:
    """Review the selected candidate batch and persist each decision immediately."""
    store = RunStore(database)
    store.initialize()
    batch_id = store.latest_selection_batch(run_id, purpose="initial_review")
    if batch_id is None:
        raise typer.BadParameter(f"Run {run_id!r} has no review batch yet")

    candidates = store.list_batch_candidates(run_id, batch_id)
    pending = [candidate for candidate in candidates if candidate["review_status"] == "pending"]
    curator = Curator(
        source=YouTubeSource(),
        state=store,
        artifacts=ArtifactStore(artifact_root),
        staging_root=artifact_root / ".staging",
    )
    if not pending:
        packet = curator.refresh_review_packet(run_id)
        console.print(
            f"No pending candidates in this batch. Run `collect --resume {run_id}` to build the next batch."
        )
        console.print(f"Review packet: [bold]{packet}[/bold]")
        return

    for candidate in pending:
        console.rule(
            f"{candidate['batch_rank']}. {candidate['source_metadata'].get('title', '(untitled)')}"
        )
        console.print(
            f"Interval: {_format_time(candidate['start_ms'])}–{_format_time(candidate['end_ms'])}"
        )
        source_url = candidate["canonical_url"]
        separator = "&" if "?" in source_url else "?"
        console.print(f"Open: {source_url}{separator}t={candidate['start_ms'] // 1000}s")
        queries = candidate["discovery"].get("queries", [])
        if queries:
            console.print(f"Found by: {', '.join(queries)}")
        for evidence in candidate["evidence"][:3]:
            if evidence.get("kind") == "caption_overlap":
                console.print(f"Caption: {evidence.get('text', '')}")
            elif evidence.get("kind") == "sparse_metadata_fallback":
                console.print("Evidence: sparse visual spot-check; no relevant caption span was found.")
        if (candidate.get("relevance") or {}).get("confusing_case_match"):
            console.print("Weak match to a configured confusing case; check this as a possible negative.")
        while True:
            choice = typer.prompt(
                "[p]ositive / [n]egative / [h]ard negative / [a]mbiguous / [s]kip / [q]uit",
                default="s",
            ).strip().casefold()
            if choice in {"p", "n", "h", "a", "s", "q"}:
                break
            console.print("Choose p, n, h, a, s, or q.", style="yellow")
        if choice == "q":
            break
        if choice == "s":
            continue
        labels = {
            "p": ("positive", False),
            "n": ("negative", False),
            "h": ("negative", True),
            "a": ("ambiguous", False),
        }
        label, hard_negative = labels[choice]
        rationale = typer.prompt("Note (optional)", default="", show_default=False)
        curator.record_review(
            run_id=run_id,
            candidate_id=candidate["candidate_id"],
            label=label,
            label_origin="human",
            reviewer=reviewer,
            rationale=rationale or ("hard_negative" if hard_negative else None),
            hard_negative=hard_negative,
        )
        console.print("Saved.", style="green")

    packet = curator.refresh_review_packet(run_id)
    console.print(f"Updated review packet: [bold]{packet}[/bold]")


def _format_time(milliseconds: int) -> str:
    seconds = milliseconds // 1000
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


if __name__ == "__main__":
    app()
