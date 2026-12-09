
"""Render fictional examples through the production templates."""
from datetime import datetime, timezone
from pathlib import Path

from formatters.messages import render
from models import Candidate

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
STATUS = "https://www.wikimediastatus.net/"
EVENTS = "https://meta.wikimedia.org/wiki/Special:AllEvents"
HACKATHON = "https://www.mediawiki.org/wiki/Wikimedia_Hackathon"
TOOL = "https://meta.wikimedia.org/wiki/QuickStatements_3.0/Documentation/User_guide"
RELEASES = "https://www.mediawiki.org/wiki/Release_notes"
MOROCCO = "https://meta.wikimedia.org/wiki/WikiTechMa_%E2%80%94_Wikimedia_Morocco_Technical_Initiative"


def sample(category, title, url, text="", project="", **fields):
    return Candidate("example", category, title, url, category, NOW.isoformat(),
                     text, project, "en", fields=fields)


def examples():
    return (
        sample("incident", "Wikidata Query Service returns errors", STATUS,
               "Some WDQS queries fail before returning results. Editors can continue making direct Wikidata edits.",
               "WDQS", status="identified", severity="major", services="Wikidata Query Service",
               started="2026-12-09T09:00:00Z",
               action="Pause scheduled bulk queries until the next status update."),
        sample("resolved", "Wikidata Query Service returns errors", STATUS,
               "WDQS query success rates have returned to normal. Resubmit jobs that failed during the incident.",
               "WDQS", started="2026-12-09T09:00:00Z", resolved="2026-12-09T11:10:00Z"),
        sample("maintenance", "MediaWiki login maintenance", STATUS, status="scheduled",
               services="Wikimedia authentication", start="2026-12-14T08:00:00Z", end="2026-12-14T08:30:00Z",
               impact="New sign-ins may fail during the maintenance window. Existing sessions remain active.",
               action="Sign in before the maintenance window if you plan to edit."),
        sample("event", "Wikimedia Developer Workshop", HACKATHON,
               "Tool developers will run hands-on workshops on testing Lua modules and documenting shared gadgets.",
               "MediaWiki", organizer="Wikimedia affiliate", start="2027-03-20", end="2027-03-22",
               location="Tokyo", country="Japan", registration_deadline="2027-02-15T14:00:00Z",
               scholarship_deadline="2027-02-01", registration_url=EVENTS, scholarship_url=HACKATHON,
               fees="Free", scholarship="Limited travel grants", ma_eligibility="Confirmed",
               format="Hybrid", online=True, language="English",
               requirements="Open to all Wikimedia contributors with an interest in gadgets or templates.",
               why="Remote participants can use the testing exercises on Darija and Tamazight wiki modules."),
        sample("opportunity", "Wikimedia Tool Maintainer Fellowship", HACKATHON,
               organizer="Wikimedia affiliate", location="Online", application_deadline="2027-01-15T18:00:00Z",
               application_url=EVENTS, funding="A fixed stipend for selected fellows", ma_eligibility="Confirmed",
               format="Online", language="English", requirements="Maintain a public Wikimedia tool and propose a reliability improvement.",
               benefits="Three months of mentoring, a stipend and a peer review of the proposed improvement."),
        sample("update", "Toolforge updates its default Python runtime", "https://wikitech.wikimedia.org/wiki/Portal:Toolforge/Changelog",
               project="Toolforge", effective="2027-01-12", purpose="New builds use Python 3.13 when no runtime version is pinned.",
               affected="Maintainers of Toolforge build-service tools.", why="Unpinned builds can pick up Python 3.13 after their next rebuild.",
               action="Pin your supported Python version and check dependencies before rebuilding."),
        sample("security", "MediaWiki maintenance branches receive a security fix", RELEASES,
               project="MediaWiki", severity="High", affected="MediaWiki 1.43.x before 1.43.14",
               risk="The issue affects access checks for restricted pages.",
               action="Upgrade to the security release for your supported branch."),
        sample("tool", "Wikidata batch review tool", TOOL, purpose="Preview a proposed batch of Wikidata statement edits before submitting.",
               audience="Wikidata editors and batch maintainers", supported="Wikidata. English and French interface.",
               instructions="Paste your batch and review validation errors before submitting.", tool_url="https://qs-dev.toolforge.org/",
               docs=TOOL),
        sample("morocco", "WikiTechMa template testing clinic", MOROCCO, start="2027-01-23",
               organizer="Wikimedia Morocco", location="Rabat", audience="Darija and Tamazight wiki template maintainers",
               purpose="Participants will test shared templates and document failures before updating the live versions.",
               action="Bring one template or Lua module to review. Sign up through the event page.", registration_url=EVENTS),
        sample("reminder", "Wikimedia Tool Maintainer Fellowship", EVENTS, deadline="2026-12-10T12:00:00Z",
               deadline_label="Application deadline", days=1, ma_eligibility="Confirmed", funding="A fixed stipend"),
        sample("digest", "Weekly digest", "", range="07–13 December 2026", groups={
            "🚨 Major technical incidents": [{"title": "Wikidata Query Service restored", "summary": "Query success rates returned to normal.", "url": STATUS}],
            "🛠️ Important technical changes": [{"title": "Toolforge Python runtime", "summary": "Pin your runtime before rebuilding.", "url": "https://wikitech.wikimedia.org/wiki/Portal:Toolforge/Changelog"}],
            "🌍 Upcoming technical events": [{"title": "Wikimedia Developer Workshop", "summary": "Remote workshops and a travel-grant option.", "url": HACKATHON}],
            "🎓 Open opportunities and scholarships": [{"title": "Wikimedia Tool Maintainer Fellowship", "summary": "Stipend and three months of mentoring.", "url": EVENTS}],
            "🇲🇦 Moroccan technical activities": [{"title": "WikiTechMa template testing clinic", "summary": "Hands-on testing in Rabat.", "url": MOROCCO}],
        }),
    )


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    intro = ("# WikiTechMa V10 Telegram samples\n\n"
             "All scenarios and announcement details below are fictional. Links are official "
             "reference pages used to demonstrate the layout.\n\n")
    fence = chr(96) * 3
    args.output.write_text(intro + "\n\n".join(
        "## " + message.splitlines()[0] + f"\n\n{fence}text\n" + message + "\n" + fence
        for candidate in examples() if (message := render(candidate, NOW))) + "\n",
        encoding="utf-8", newline="\n")
