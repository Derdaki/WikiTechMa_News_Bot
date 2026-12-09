# WikiTechMa V10 Telegram samples

All scenarios and announcement details below are fictional. Links are official reference pages used to demonstrate the layout.

## 🚨 SERVICE INCIDENT | Wikidata Query Service

```text
🚨 SERVICE INCIDENT | Wikidata Query Service
Wikidata Query Service returns errors
🔴 Status: Identified
⚠️ Severity: Major
🖥️ Affected services: Wikidata Query Service
🕒 Started: 09 Dec 2026, 09:00 Morocco time

Impact
Some WDQS queries fail before returning results. Editors can continue making direct Wikidata edits.

Recommended action
Pause scheduled bulk queries until the next status update.
🔗 Official source: https://www.wikimediastatus.net/

#WikiTechMa #Incident
```

## ✅ SERVICE RESTORED | WDQS

```text
✅ SERVICE RESTORED | WDQS
Wikidata Query Service returns errors
🟢 Status: Resolved
🕒 Started: 09 Dec 2026, 09:00 Morocco time
🕒 Resolved: 09 Dec 2026, 11:10 Morocco time
⏱️ Duration: 2 hours 10 minutes

Resolution
WDQS query success rates have returned to normal. Resubmit jobs that failed during the incident.
🔗 Official source: https://www.wikimediastatus.net/

#WikiTechMa #Resolved
```

## ⚠️ SCHEDULED MAINTENANCE

```text
⚠️ SCHEDULED MAINTENANCE
MediaWiki login maintenance
🔵 Status: Scheduled
🖥️ Affected services: Wikimedia authentication
📅 Date: 14 Dec 2026
🕒 Start: 14 Dec 2026, 08:00 Morocco time
🕒 End: 14 Dec 2026, 08:30 Morocco time
⏱️ Expected duration: 30 minutes

Expected impact
New sign-ins may fail during the maintenance window. Existing sessions remain active.

Preparation
Sign in before the maintenance window if you plan to edit.
🔗 Official announcement: https://www.wikimediastatus.net/

#WikiTechMa #Maintenance
```

## 🌍 WIKIMEDIA TECHNICAL EVENT

```text
🌍 WIKIMEDIA TECHNICAL EVENT
Wikimedia Developer Workshop
🏢 Organizer: Wikimedia affiliate
📍 Location: Tokyo, Japan
📅 Event dates: 20 Mar 2027 → 22 Mar 2027
⏳ Registration deadline: 15 Feb 2027, 14:00 Morocco time
💰 Participation fees: Free
🎓 Scholarships: Limited travel grants
⏳ Scholarship deadline: 01 Feb 2027
🇲🇦 Moroccan eligibility: Confirmed
💻 Format: Hybrid
🗣️ Language: English

About the event
Tool developers will run hands-on workshops on testing Lua modules and documenting shared gadgets.

Who should participate?
Open to all Wikimedia contributors with an interest in gadgets or templates.

Why it matters to Moroccan contributors
Remote participants can use the testing exercises on Darija and Tamazight wiki modules.
🔗 Official event page: https://www.mediawiki.org/wiki/Wikimedia_Hackathon
🔗 Registration: https://meta.wikimedia.org/wiki/Special:AllEvents
🔗 Scholarship application: https://www.mediawiki.org/wiki/Wikimedia_Hackathon

#WikiTechMa #Event
```

## 🎓 TECHNICAL OPPORTUNITY

```text
🎓 TECHNICAL OPPORTUNITY
Wikimedia Tool Maintainer Fellowship
🏢 Organizer: Wikimedia affiliate
📍 Location: Online
⏳ Application deadline: 15 Jan 2027, 18:00 Morocco time
💰 Funding: A fixed stipend for selected fellows
🇲🇦 Moroccan eligibility: Confirmed
💻 Participation format: Online
🗣️ Required language: English

Requirements
Maintain a public Wikimedia tool and propose a reliability improvement.

Benefits
Three months of mentoring, a stipend and a peer review of the proposed improvement.
🔗 Official application: https://meta.wikimedia.org/wiki/Special:AllEvents
🔗 Programme details: https://www.mediawiki.org/wiki/Wikimedia_Hackathon

#WikiTechMa #Opportunity
```

## 🛠️ TECHNICAL UPDATE | Toolforge

```text
🛠️ TECHNICAL UPDATE | Toolforge
Toolforge updates its default Python runtime
📅 Effective date: 12 Jan 2027

What changed?
New builds use Python 3.13 when no runtime version is pinned.

Who is affected?
Maintainers of Toolforge build-service tools.

Why it matters
Unpinned builds can pick up Python 3.13 after their next rebuild.

Action required
Pin your supported Python version and check dependencies before rebuilding.
🔗 Documentation: https://wikitech.wikimedia.org/wiki/Portal:Toolforge/Changelog

#WikiTechMa #TechnicalUpdate
```

## 🔐 SECURITY ALERT

```text
🔐 SECURITY ALERT
MediaWiki maintenance branches receive a security fix
⚠️ Severity: High
🖥️ Affected software: MediaWiki 1.43.x before 1.43.14
📅 Published: 09 Dec 2026, 12:00 Morocco time

Risk
The issue affects access checks for restricted pages.

Recommended action
Upgrade to the security release for your supported branch.
🔗 Security announcement: https://www.mediawiki.org/wiki/Release_notes

#WikiTechMa #Security
```

## 🧰 NEW WIKIMEDIA TOOL

```text
🧰 NEW WIKIMEDIA TOOL
Wikidata batch review tool

Purpose
Preview a proposed batch of Wikidata statement edits before submitting.

Useful for
Wikidata editors and batch maintainers

Supported projects and languages
Wikidata. English and French interface.

How to use it
Paste your batch and review validation errors before submitting.
🔗 Access the tool: https://qs-dev.toolforge.org/
🔗 Documentation: https://meta.wikimedia.org/wiki/QuickStatements_3.0/Documentation/User_guide

#WikiTechMa #Tools
```

## 🇲🇦 WIKIMEDIA MOROCCO | TECH NEWS

```text
🇲🇦 WIKIMEDIA MOROCCO | TECH NEWS
WikiTechMa template testing clinic
🏢 Organizer: Wikimedia Morocco
📍 Location: Rabat
📅 Date: 23 Jan 2027
👥 Target participants: Darija and Tamazight wiki template maintainers

About the initiative
Participants will test shared templates and document failures before updating the live versions.

How to participate
Bring one template or Lua module to review. Sign up through the event page.
🔗 Official source: https://meta.wikimedia.org/wiki/WikiTechMa_%E2%80%94_Wikimedia_Morocco_Technical_Initiative
🔗 Registration: https://meta.wikimedia.org/wiki/Special:AllEvents

#WikiTechMa #Morocco
```

## ⏰ APPLICATION DEADLINE REMINDER

```text
⏰ APPLICATION DEADLINE REMINDER
Wikimedia Tool Maintainer Fellowship
📅 Application deadline: 10 Dec 2026, 12:00 Morocco time
⌛ Time remaining: 1 day
🇲🇦 Eligibility: Confirmed
💰 Funding: A fixed stipend
🔗 Apply: https://meta.wikimedia.org/wiki/Special:AllEvents

#WikiTechMa #Reminder
```

## 📊 WIKITECHMA WEEKLY DIGEST

```text
📊 WIKITECHMA WEEKLY DIGEST
07–13 December 2026

🚨 Major technical incidents
• Wikidata Query Service restored — Query success rates returned to normal.
https://www.wikimediastatus.net/

🛠️ Important technical changes
• Toolforge Python runtime — Pin your runtime before rebuilding.
https://wikitech.wikimedia.org/wiki/Portal:Toolforge/Changelog

🌍 Upcoming technical events
• Wikimedia Developer Workshop — Remote workshops and a travel-grant option.
https://www.mediawiki.org/wiki/Wikimedia_Hackathon

🎓 Open opportunities and scholarships
• Wikimedia Tool Maintainer Fellowship — Stipend and three months of mentoring.
https://meta.wikimedia.org/wiki/Special:AllEvents

🇲🇦 Moroccan technical activities
• WikiTechMa template testing clinic — Hands-on testing in Rabat.
https://meta.wikimedia.org/wiki/WikiTechMa_%E2%80%94_Wikimedia_Morocco_Technical_Initiative

#WikiTechMa #Digest
```
