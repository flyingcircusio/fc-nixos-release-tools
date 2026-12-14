import csv
import datetime
from pathlib import Path

from rich import print
from rich.markdown import Markdown
from rich.prompt import Confirm, Prompt

from release.state import Release

from .command import Command, step
from .git import FC_NIXOS
from .markdown import MarkdownTree
from .utils import trigger_doc_update, wait_for_successful_hydra_build


def confirm_default_branch() -> str:
    default_branch = FC_NIXOS.default_branch()
    while (
        branch := Prompt.ask(
            "Enter the fc-nixos branch to use for the changelog. This should be the default branch.",
            default=default_branch,
        )
    ) is None:
        continue
    return branch


def update_index(release: Release) -> None:
    assert release.date

    release_index_file = (
        FC_NIXOS.path / f"src/changes/{release.date.year}/index.csv"
    )
    with release_index_file.open("r", newline="", encoding="utf-8") as f:
        rows = list(csv.reader(f))

    rows.insert(
        1,
        [
            f"[{release.date.year}_{release.release_num}]({release.date.year}/r{release.release_num}.md)",
            release.date.isoformat(),
            ", ".join(release.branches.keys()),
        ],
    )

    with release_index_file.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerows(rows)

    FC_NIXOS._git(
        "add",
        str(release_index_file.relative_to(FC_NIXOS.path)),
    )


def next_release_id(date: datetime.date) -> str:
    FC_NIXOS.ensure_repo()
    FC_NIXOS.checkout(confirm_default_branch(), reset=True, clean=True)

    years = sorted(
        int(e.name)
        for e in FC_NIXOS.path.glob("doc/src/changes/*")
        if e.is_dir() and e.name.isdigit()
    )
    if not years or years[-1] != date.year:
        return f"{date.year}_001"

    releases = [
        e.name.removesuffix(".md").removeprefix("r")
        for e in FC_NIXOS.path.glob(f"doc/src/changes/{years[-1]}/r*.md")
        if e.is_file()
    ]
    releases = sorted(int(r) for r in releases if r.isdigit())
    if not releases:
        return f"{date.year}_001"
    return f"{years[-1]}_{releases[-1] + 1:03}"


def collect_changelogs(release) -> MarkdownTree:
    changelog = MarkdownTree.from_sections(
        "Impact",
        *(f"NixOS {k} platform" for k in sorted(release.work_branches)),
        "Detailed Changes",
    )
    for _, branch in sorted(release.work_branches.items()):
        frag = MarkdownTree.from_str(branch.changelog)
        frag["Impact"].add_header(branch.nixos_version)
        frag.rename(
            "NixOS XX.XX platform", f"NixOS {branch.nixos_version} platform"
        )
        if frag["Detailed Changes"].entries:
            frag["Detailed Changes"] = (
                f"- NixOS {branch.nixos_version}: "
                + ", ".join(
                    e.removeprefix("- ")
                    for e in frag["Detailed Changes"].entries
                )
            )
        changelog |= frag
    changelog.move_to_end("Detailed Changes")
    changelog.entries.insert(
        0, "*All releases: [changelog archive](../index.md).*"
    )
    changelog.add_header(f"Release {release.id} ({release.date.isoformat()})")
    changelog.entries.insert(0, f"---\ndate: '{release.date.isoformat()}'\n---")

    print(Markdown(changelog.to_str()))
    print()

    while (
        Prompt.ask(
            "Do you want to [green]edit[/green] the changelog or [green]continue[/green]?",
            choices=["edit", "continue"],
        )
        == "edit"
    ):
        changelog.open_in_editor()
        print(Markdown(changelog.to_str()))
        print()

    return changelog


class Doc(Command):
    """Finalize the documentation for this release"""

    @step(skip_seen=False)
    def docs(self):
        """Verify all branches are marked as tested"""
        branches = list(self.release.work_branches)
        print(
            "This will release the changelog for the following versions: "
            + ", ".join(branches)
        )

        for branch in self.release.work_branches.values():
            if not branch.tested:
                print(f"[red]'{branch.nixos_version}' is not tested")
                raise RuntimeError()

    @step(skip_seen=False)
    def fetch_repo(self):
        """Update documentation repository"""
        FC_NIXOS.ensure_repo()
        FC_NIXOS.checkout(confirm_default_branch(), reset=True, clean=True)

    @step
    def collect_changelogs(self):
        """Collect changelogs from all branches and update index"""
        changelog = collect_changelogs(self.release)

        new_file = (
            FC_NIXOS.path
            / f"src/changes/{self.release.year}/r{self.release.release_num}.md"
        )
        new_file.parent.mkdir(exist_ok=True)
        new_file.write_text(changelog.to_str())

        update_index(self.release)

        FC_NIXOS._git("add", str(new_file.relative_to(FC_NIXOS.path)))
        FC_NIXOS._git("commit", "-m", f"add changelog {self.release.id}")

    @step
    def push(self):
        """Push changes"""
        FC_NIXOS._git("push", "origin", "master")
        print("Changes have been pushed.")

    @step
    def trigger_changelog_update(self):
        """Update documentation on website"""
        commit_hash = FC_NIXOS.rev_parse("master")
        wait_for_successful_hydra_build("doc", commit_hash, "platformDoc")
        trigger_doc_update()

        print(
            f" > The changelogs are available at {self.release.changelog_url}"
        )
        print()
        while not Confirm.ask(
            "[purple]Have you spot-checked the changelog for proper rendering?"
        ):
            pass
