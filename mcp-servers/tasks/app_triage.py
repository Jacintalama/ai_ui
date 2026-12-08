"""Which app fits what the person wants, connected or not (2026-11-12).

Lukas, 2026-11-12: "I would want the decisions API to see all the skills,
all the integrations ... Even though it's not integrated yet, seeing all of
those possible connections, and recommending the right one to the end user."
He calls it the triage agent. Jev picks the apps (agent_jev.pick_apps); this
module is everything after that, and it is pure: no network, no database, no
model, so every rule is tested on its own.

**No guessing.** Each app's `can` sentence names the tools it rests on in
`tools`, and tests/test_triage_recommends_apps.py fails when one of them does
not exist. `cannot` says what is missing, so the assistant never promises a
write that no tool can do. Measured 2026-11-12: Airtable, Notion and n8n are
read-only on this platform, GitHub cannot create a repository, Zapier can
only start a Zap that already exists.

Design: docs/plans/2026-11-12-triage-agent-design.md.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

#: Apps recommended in one answer. More is a catalogue, not a recommendation.
MAX_APPS = 3

#: What `#aiui-connect:<id>` opens in the main chat (integrations-ui.js): the
#: Google apps go straight to their sign-in, an app whose OAuth is ready on
#: this server to its own login (2026-11-17), and every other id opens the
#: Connections panel, where its card is. The chat then carries on once the
#: app is connected.
CONNECT = "#aiui-connect:"

#: What `#aiui-open:<place>` opens in the main chat (integrations-ui.js): a
#: page of the platform, in its pane, as its sidebar entry would. Only the
#: places listed here; the page keeps the same list.
OPEN = "#aiui-open:"
OPEN_PLACES = ("app-builder", "cronjobs", "ai-agents", "video-generation",
               "channel")


@dataclass(frozen=True)
class App:
    id: str
    label: str
    #: What it is for, in the words a person would use. The whole basis on
    #: which Jev picks it, so a goal missing from here is never matched.
    note: str
    #: What IO can do with it once connected. Rests on `tools`.
    can: str
    #: The tools `can` rests on: mytools.PROVIDER_TOOLS names, or for the
    #: Google apps the main chat's tool id itself.
    tools: tuple
    #: What IO cannot do with it yet, said rather than left to be assumed.
    cannot: str = ""
    #: Apps in the same group are alternatives: one picked brings the other,
    #: so the person is shown the choice and not only one side of it.
    group: str = ""
    #: The case for this side of a choice, in a sentence.
    pros: str = ""
    #: Other words an answer uses for it ("your calendar"), so an answer
    #: that already named it is not given a second introduction.
    says: tuple = ()


_APPS = (
    App("gmail", "Gmail",
        "email: reading, searching, drafting or sending email, including "
        "emails to a list of leads or customers",
        "read, search, draft and send email",
        ("gmail",)),
    App("calendar", "Google Calendar",
        "a calendar: events, meetings, appointments and booking time",
        "read the calendar and add, move or delete events",
        ("calendar",), says=("calendar",)),
    App("gdrive", "Google Drive",
        "storing, finding or reading files, documents and spreadsheets",
        "find and read files in Drive",
        ("gdrive",), says=("drive",)),
    App("airtable", "Airtable",
        "a database made of tables, like a spreadsheet, for keeping records: "
        "leads, customers, contacts, orders, inventory, or any list of things "
        "to store, sort and filter",
        "read your bases, tables and rows, make a new table, add rows and "
        "change a row",
        ("list_my_bases", "list_tables", "list_records", "create_table",
         "create_record", "create_records", "update_record"),
        # "cannot change a column from text to a dropdown" is measured,
        # not assumed: PATCH on a field answers 422 "Changing a
        # field's type or number precision is not currently
        # supported", and there is no delete-table endpoint at all
        # (404). Both checked against a real base on 2026-11-16. A
        # person who asks for either should be told, not left with a
        # 422 that reads like a broken connector.
        cannot="make a new base, delete a table or a row, or change a "
               "column's type once it exists, such as turning a text "
               "column into a dropdown"),
    # Deliberately NO `says=("vercel",)`. PLATFORM already has a Vercel
    # entry and it owns that word: "deploy it to Vercel" is a request to
    # use the App Builder's own button, not to read an account. This entry
    # is for the other half, which nothing could answer before: "what is
    # in my Vercel", "did my deploy work".
    App("vercel", "Vercel",
        "looking at what is already in their own Vercel account: which "
        "projects exist, which deployments ran, and whether one is ready "
        "or failed. Not a request to deploy or publish anything",
        "list your Vercel projects and recent deployments, and say "
        "whether each one is ready, building or failed",
        ("list_projects", "list_deployments", "get_project", "whoami"),
        # A bare verb phrase, because the brief drops it into two
        # slots: "IO cannot yet %s, so do not offer to %s with it".
        # Two sentences here rendered "...is the Publish button in
        # the App Builder yet." How to deploy belongs to the PLATFORM
        # entry, which already says it.
        cannot="deploy, publish or delete anything"),
    App("outlook", "Outlook",
        "email, calendar and contacts on Microsoft 365 or Outlook.com: "
        "reading and sending mail, what is on the calendar, booking a "
        "meeting, and the address book. Half of business is not on "
        "Gmail",
        "read and search your mail, send mail as you, see your calendar "
        "including recurring meetings, add an event, and list your "
        "contacts",
        ("list_mail", "search_mail", "get_mail", "send_mail",
         "list_events", "create_event", "list_contacts"),
        cannot="delete mail, reply to a thread, or change or cancel an "
               "event once it is made",
        says=("outlook", "microsoft", "office 365", "microsoft 365")),
    App("hubspot", "HubSpot",
        "a CRM for sales: leads, contacts, companies and deals, and keeping "
        "track of following up with customers",
        "list contacts, deals and companies, and add a new contact",
        ("list_contacts", "list_deals", "list_companies", "create_contact"),
        cannot="change or delete contacts"),
    App("github", "GitHub",
        "keeping the code and files of a website or app stored with every "
        "version kept, going back to an older version, sharing code with "
        "other people, issues and pull requests",
        "read repositories and pull requests, make a branch, save a file "
        "as a commit, open a pull request, approve, review or comment on "
        "one, and open or comment on issues",
        ("list_my_repos", "list_repo_pull_requests", "read_pull_request",
         "create_branch", "write_file", "create_pull_request",
         "review_pull_request", "comment_on_pull_request", "create_issue",
         "comment_on_issue"),
        cannot="create a new repository"),
    App("clickup", "ClickUp",
        "a project board for tasks and to-dos: creating tasks, assigning "
        "people, moving tasks between columns and tracking a team's work",
        "create and update tasks, assign people and move tasks between "
        "columns",
        ("create_task", "update_task")),
    App("todoist", "Todoist",
        "a personal to-do list: tasks with due dates, reminders of what "
        "is due today or overdue, projects and labels for one person's "
        "own work",
        "list projects and tasks, find what is due today or overdue, add "
        "a task with a due date and priority, change, move, complete or "
        "reopen one, and comment on it",
        ("list_projects", "find_tasks", "create_task", "update_task",
         "move_task", "complete_task", "comment_on_task"),
        # Completing is how Todoist retires a task, and it can be reopened.
        # A delete cannot be undone, so it is left out on purpose.
        cannot="delete a task or a project, make a project, or share one "
               "with somebody",
        says=("todoist",)),
    App("linear", "Linear",
        "issue tracking for a product or engineering team: bugs, feature "
        "requests, an issue moving through Todo, In Progress and Done, "
        "issues named like ENG-123",
        "list your teams and their states, see your open issues or a "
        "team's, search issues, read one with its comments, create an "
        "issue, move it to another state or change its priority, due date "
        "or owner, and comment on it",
        ("list_teams", "my_issues", "search_issues", "get_issue",
         "create_issue", "update_issue", "comment_on_issue"),
        cannot="delete or archive an issue, or make a team, project or "
               "cycle",
        says=("linear",)),
    # Labelled monday.com, with NO says=("monday",): Monday is a weekday,
    # and "every Monday at 9" must not read as naming this app.
    App("monday", "monday.com",
        "a team's work board on monday.com: boards of items with a status, "
        "an owner and a due date in columns, grouped into sections, the "
        "work tracker many agencies and operations teams run on",
        "list your boards, see a board's columns and groups, list or "
        "search its items, read one with its updates, create an item, "
        "change its status, date or other columns, move it to another "
        "group, and post an update on it",
        ("list_boards", "get_board", "list_items", "search_items",
         "get_item", "create_item", "update_item", "move_item",
         "comment_on_item"),
        cannot="delete or archive an item, make a board, a group or a "
               "column, or search every board at once"),
    # Other people booking time WITH you through a link. Booking time on
    # your own calendar is Google Calendar's or Outlook's.
    App("calendly", "Calendly",
        "a booking page where other people book a meeting with you: "
        "scheduling links to send to clients or leads, the meetings they "
        "booked, and the open slots they can pick",
        "list your event types, see the meetings people booked and who is "
        "coming with their answers, find your open times, make a one-time "
        "booking link for one person, and book someone into one of your "
        "event types",
        ("list_event_types", "list_events", "get_event", "list_invitees",
         "list_available_times", "create_scheduling_link", "book_meeting"),
        cannot="cancel or reschedule a meeting (each invitee's own cancel "
               "and reschedule links are shown instead), or make or change "
               "an event type",
        says=("calendly",)),
    # A design to build FROM. Building it is the App Builder's.
    App("figma", "Figma",
        "a design made in Figma: a website, landing page or app screen "
        "someone designed and wants built as it looks, its layout, text, "
        "colours and fonts, and the comments on it",
        "read a design file's pages and frames, read a frame's layers with "
        "their sizes, layout, colours, fonts and text, get a picture of a "
        "frame, read the comments and add one",
        ("get_file", "get_file_info", "get_frame", "get_frame_image",
         "list_comments", "add_comment"),
        cannot="edit the design itself, list your files (paste the file's "
               "link), or read a design more than a few times a month on "
               "Figma's free Starter plan or a View seat",
        says=("figma",)),
    App("asana", "Asana",
        "a team's work tracker: projects, tasks with owners and due dates, "
        "sections a task moves through, and seeing what is assigned to you",
        "list workspaces, projects and sections, see the open tasks in a "
        "project or the ones assigned to you, add a task with a due date "
        "and an owner, change, move, complete or reopen one, and comment "
        "on it",
        ("list_projects", "my_tasks", "list_project_tasks", "create_task",
         "update_task", "move_to_section", "complete_task",
         "comment_on_task"),
        # Search is premium only (402 on a free account), and a delete
        # cannot be undone, so both are left out on purpose.
        cannot="search across tasks, delete a task or a project, or make a "
               "project",
        says=("asana",)),
    App("trello", "Trello",
        "a simple board of cards in columns for tasks and to-dos",
        "create, move, assign, comment on and complete cards",
        ("create_card", "update_card", "assign_member_to_card",
         "comment_on_card", "complete_card")),
    App("jira", "Jira",
        "issue tracking for a software team: bugs, stories, epics, a "
        "backlog, sprints and moving work through a workflow of statuses",
        "list your projects, search issues with JQL, read one issue, create "
        "an issue and comment on one",
        ("list_my_projects", "search_issues", "get_issue", "create_issue",
         "comment_on_issue"),
        # Both need a second call to look an id up first: a transition by
        # its id from /issue/{key}/transitions, an assignee by accountId.
        # Until those exist, saying so is the difference between a person
        # checking their board and a person wondering why it did not move.
        cannot="change an issue's status or assignee, or delete anything",
        says=("jira",)),
    App("linkedin", "LinkedIn",
        "posting to LinkedIn: sharing an update, an article or a link "
        "with your professional network",
        "post an update or a link on LinkedIn as you, publicly or to your "
        "connections only",
        ("create_post",),
        # LinkedIn's open permissions are these and no more. Everything
        # else is partner-gated, and saying so is the difference between
        # a person connecting it for the right reason and connecting it
        # expecting a feed reader.
        cannot="read your feed, your connections, anybody's profile, a "
               "company page or any analytics",
        says=("linkedin",)),
    App("dropbox", "Dropbox",
        "cloud storage for files and folders: finding a file, seeing what "
        "is in a folder, when something was last changed",
        "list a folder, search your files by name, read one file's details, "
        "read what is written inside a text file, save a new text file, and "
        "make a link to a file that you can send to somebody",
        ("list_folder", "search_files", "get_metadata", "read_file",
         "upload_file", "share_link"),
        #
        # "the contents of a file" moved out of this line on 2026-11-19
        # when read_file shipped, "upload" on 2026-11-20 when upload_file
        # did, and "make a share link" the same day when share_link did.
        # A `cannot` that denies what a tool now does costs the same as
        # one that promises what no tool does: it is the whole contract
        # either way.
        #
        # "change or delete a file that is already there" is not hedging:
        # the upload goes out with `mode: add` and `autorename`, so a
        # save onto an occupied path is saved alongside under a numbered
        # name. Dropbox guarantees it, not us.
        cannot="read a file that is not text, such as a pdf, an image or a "
               "spreadsheet, or change or delete a file that is already "
               "there",
        says=("dropbox",)),
    App("notion", "Notion",
        "pages and databases for notes, documents, a wiki or to-do lists",
        "search pages and databases, read a page's properties and list a "
        "database's rows",
        ("search", "get_page", "query_database"),
        cannot="read a page's text, or write or change pages, unless "
               "you sign in with Notion"),
    App("n8n", "n8n",
        "automation workflows that connect apps and run steps on their own, "
        "when something happens or on a timer",
        "list your workflows, read one, see its recent runs, build a "
        "new workflow, change an existing one, switch one on or off, "
        "and link AIUI to your n8n so a workflow can use the apps you "
        "connected in AIUI without connecting them again",
        ("list_my_workflows", "get_workflow", "list_executions",
         "create_workflow", "update_workflow", "activate_workflow",
         "deactivate_workflow", "delete_workflow", "link_aiui"),
        # "link AIUI" added 2026-11-23: it is why each user brings their
        # own n8n (Lukas, standup 2026-11-19), and the recommendation
        # left it out. `can` is not in the Jev question (`note` is), so
        # the app_pick scores are unchanged.
        # A new workflow is created switched OFF, and a workflow that
        # is switched ON cannot be deleted until it is switched off:
        # n8n has no trash, so a delete cannot be undone (measured
        # 2026-11-17, POST .../archive answers 405).
        cannot="delete a workflow while it is switched on, or undo a "
               "delete once it is done",
        group="automation",
        pros="Source-available (fair-code) and can be self-hosted, so it "
             "costs only the server it runs on (or a paid n8n Cloud plan); "
             "more control and custom code, but more setup."),
    App("zapier", "Zapier",
        "automation between apps without code, hosted for you: when "
        "something happens in one app, do something in another",
        "send data to a Zap you made, which starts it",
        ("send_to_zap",),
        cannot="create or change Zaps",
        group="automation",
        pros="Fully hosted with nothing to run, the quickest to start and "
             "connects to thousands of apps; the free plan is small and "
             "paid plans cost more as usage grows."),
)

#: Every app the platform can connect, in the order Jev is asked about them.
APPS = {a.id: a for a in _APPS}


@dataclass(frozen=True)
class Platform:
    """Something AIUI does itself, with no connection: picked by Jev in the
    same call as the apps, recommended as the straightforward way, and said
    by the service under the answer (`how`), because the model left alone
    suggests whatever host it read about."""
    id: str
    label: str
    note: str
    how: str
    #: Words that mean the answer already said it.
    says: tuple = ()
    #: The button under the answer: its words, and the place it opens (one
    #: of OPEN_PLACES). Live 2026-11-13 the answer said "click Publish" and
    #: gave nothing to click (2026-11-16).
    button: str = ""
    opens: str = "app-builder"
    #: What the assistant must not suggest instead, said in the brief for
    #: this entry only: "other hosting services" under a cron job made no
    #: sense once more than hosting was here (2026-11-17).
    rule: str = ""
    #: The main chat's tool that does this itself. When the tool pick chose
    #: it, the assistant is doing the job, so the button stays and the
    #: how-line goes: "say here what to do" under "Done, it runs every
    #: Monday" (review 2026-11-17).
    tool: str = ""


HOSTING_RULE = "Do not suggest other hosting services or sites."

#: Lukas, 2026-11-13: "we can deploy the application if they build it, so it
#: wouldn't need to recommend some place to deploy the application, it should
#: just recommend the most straightforward one. But see that there is a
#: possibility to deploy in Vercel." Publishing is the Publish button in the
#: App Builder (routes_projects.publish_app); Deploy to Vercel is in the same
#: window (routes_vercel.py, static/integration-docs.html).
_PLATFORM = (
    Platform("publish", "Publish",
             "putting a website or app they built here in the App Builder "
             "online so other people can visit it: publishing or deploying "
             "it, hosting it, making it live, a link to share it, or a "
             "custom domain. Not building a new one or changing one, and not "
             "an app made somewhere else",
             "To put it online, open the app in the App Builder (or its "
             "preview) and click Publish: it goes live at its own link "
             "straight away. The same window can deploy it to your own "
             "Vercel account instead, once you connect Vercel there.",
             says=("publish",), button="Publish in App Builder",
             rule=HOSTING_RULE),
    # Its own entry: asked about Publish alone, "deploy it to Vercel" scored
    # 0.46 to 0.51 even with the build in the conversation, because Vercel
    # reads as somewhere else. Measured 2026-11-13.
    # `deploy_vercel`, not `vercel`. Vercel became a connectable provider
    # on 2026-11-16, which forces an APPS entry with the id `vercel`, and
    # catalogue_ids() is list(APPS) + list(PLATFORM) numbered in order.
    # Two entries sharing one id in that list is not a cosmetic clash:
    # `plan` filters the same pick into BOTH lists, so one score would
    # have recommended connecting Vercel and deploying to it at once.
    Platform("deploy_vercel", "Deploy to Vercel",
             "a request to deploy or host an app they ALREADY built here in "
             "the App Builder on Vercel: their own Vercel account or a "
             "vercel.app link. Never a request to build, design or change a "
             "site or page, and never an app made somewhere else",
             "To put it on your own Vercel, open the app in the App Builder "
             "(or its preview), click Publish and choose Deploy to your "
             "Vercel account; the first time it asks you to connect Vercel.",
             says=("vercel",), button="Deploy to Vercel in App Builder",
             rule=HOSTING_RULE),
    # The rest of the platform (Lukas, 2026-11-16: "That's what I would like
    # for the other parts, like the app builder"). Each how-line names the
    # page by its sidebar name and says only what that page or the main
    # chat's own tool does (task-panel.js NAV_ENTRIES titles,
    # agent_jev.TOOL_NOTES).
    Platform("app_builder", "App Builder",
             "having a website, landing page, web app, online shop or "
             "dashboard built for them, or changing the look or content of "
             "one they built here. Not something that should happen when "
             "people use a site (a form filled in, an order arriving), not "
             "keeping track of records, not putting a site online, and not "
             "a question about how websites work",
             "IO builds it for you in the App Builder: open it, click "
             "New Project and describe what you want, or just ask for it "
             "here. Every version is kept, so an older one can be brought "
             "back.",
             says=("new project",), button="Open App Builder",
             opens="app-builder", tool="code",
             rule="Do not suggest other site builders or hosting services."),
    Platform("cron_jobs", "Cron Jobs",
             "something to run for them by itself on a timer or a repeating "
             "schedule, such as every morning at 8am or every Monday, or "
             "seeing, pausing or changing the jobs they already have. Not a "
             "meeting or an appointment, which is a calendar",
             "IO runs it for you on a schedule in Cron Jobs: say here what "
             "to do and when. Cron Jobs shows your jobs, where you can pause, "
             "run or delete one; ask here to change one.",
             says=("cron job",), button="Open Cron Jobs", opens="cronjobs",
             tool="schedules"),
    Platform("ai_agents", "AI Agents",
             "setting up a new AI agent of their own: a named assistant they "
             "make once, with its own instructions, to do one kind of job "
             "for them again and again, or a team of such agents. Not "
             "asking for help with something now, which this chat does "
             "itself",
             "In AI Agents you make an assistant with your own "
             "instructions, give it skills and the apps it may use, and talk "
             "to it; you can also ask here to make one.",
             # Not "ai agents": Automations' own button says that.
             says=("open ai agents",), button="Open AI Agents",
             opens="ai-agents", tool="agent_builder"),
    Platform("automations", "Automations",
             "running one of their agents by itself when something happens "
             "or arrives, such as a webhook, a form being filled in, a new "
             "lead or a matching email. Not on a timer",
             "An automation runs one of your agents when something arrives: "
             "a webhook, a form or a matching email. Set it up in AI Agents "
             "under Automation, or ask here.",
             says=("under automation",), button="Set up in AI Agents",
             opens="ai-agents", tool="automations"),
    Platform("video", "Video Generation",
             "making a short narrated video from screenshots, such as a demo "
             "or walkthrough of an app or website",
             "Video Generation turns your screenshots into a short narrated "
             "video: open it and add them.",
             says=("video generation",), button="Open Video Generation",
             opens="video-generation", tool="video"),
    Platform("channels", "Channels",
             "connecting a messaging app such as Telegram, or a terminal, "
             "so they can talk to IO or their agents from there instead of "
             "this website",
             "Channels lets you talk to IO from Telegram, a terminal and "
             "more: open Channels to connect one.",
             says=("open channels",), button="Open Channels",
             opens="channel"),
)
PLATFORM = {p.id: p for p in _PLATFORM}

#: Apps whose connection the App Builder's own deploy uses, so their
#: "cannot deploy" limit is not said beside a deploy recommendation.
DEPLOYS_WITH = ("vercel",)

#: Skills recommended in one answer.
MAX_SKILLS = 2


def catalogue_ids() -> list:
    """Every id Jev is asked about, in order: the apps, then the platform's
    own features. agent_jev.apps_request numbers its questions by this."""
    return list(APPS) + list(PLATFORM)

#: Said while the assistant works out a recommendation with no tool to run,
#: so the chat is not silent (agent_progress, 2026-10-29: a line only when it
#: is true of this message).
CHOOSING_LINE = "Choosing the right app for this..."

#: The platform's own features, as the main chat's tool pick names them, in a
#: sentence the assistant can repeat. These need no connection: they are what
#: Lukas means by "it should know that it's going to use cron jobs".
FEATURES = {
    "schedules": "Scheduled jobs: runs something for them on a timer, such "
                 "as every day at 8am",
    "automations": "Automations: runs one of their agents when something "
                   "arrives, such as a webhook, a form or a matching email",
    "code": "App Builder: builds and changes websites and apps here, keeping "
            "every version so an older one can be brought back",
    "agent_builder": "AI agents: makes agents or a team of agents for them",
    "video": "Videos: makes short videos",
    "excel_creator": "Spreadsheets: makes an Excel file",
    "creations": "Creations: makes presentations, pages, charts and small "
                 "tools right in the chat",
    "documents": "Documents: reads and writes documents",
    "server:mcp-proxy": "Web search and their connected apps",
}


def connect_href(app_id: str) -> str:
    return CONNECT + app_id


def _button(app: App) -> str:
    return "[Connect %s](%s)" % (app.label, connect_href(app.id))


#: The platform's own timer. When the tool pick chose it, the job is the
#: platform's to run, and a third-party automation app is not recommended
#: for it unless the person named one.
TIMER_TOOL = "schedules"
AUTOMATION_GROUP = "automation"


def _named(app: App, text: str) -> bool:
    return app.label.lower() in str(text or "").lower()


#: A repeating time in the person's own words: "each morning", "every day at
#: 8am", "every Monday", "every 2 hours", "daily at 6pm". Not "every time
#: someone ...", which is something arriving, nor "my weekly review".
_TIMER_WORDS = re.compile(
    r"\b(?:every|each)\s+(?:single\s+)?(?:"
    r"morning|afternoon|evening|night|day|weekday|weekend|week|month|hour"
    r"|monday|tuesday|wednesday|thursday|friday|saturday|sunday"
    r"|\d+\s*(?:minutes?|mins?|hours?|days?|weeks?|am|pm)"
    r")s?\b"
    r"|\b(?:daily|weekly|hourly|nightly|monthly)\s+at\b", re.I)


def on_a_timer(text) -> bool:
    """True when the message asks for something on a repeating time."""
    return bool(_TIMER_WORDS.search(str(text or "")))


def plan(picks, connected, tools, text: str = "", skills=None,
         pool=None) -> dict:
    """What the assistant is told and the buttons are drawn from.

    `picks` is [(app id, score)] from Jev, `connected` the person's
    connections by provider id, `tools` the tool ids the tool pick chose,
    `text` the person's message. Best first, at most MAX_APPS, unknown ids
    dropped, and an app in a group brings the rest of its group straight
    after it.

    A job on a timer is the platform's (Lukas, 2026-11-12: "every 8 a.m.,
    read my email ... it's going to use cron jobs and it's going to use
    Gmail integration"). Measured live for that message: Jev scored n8n
    0.96 and Zapier 0.90 beside Gmail 0.92, while the tool pick chose
    schedules. So with schedules picked, n8n and Zapier are dropped unless
    the person named one of them.

    The words count too (2026-11-30): "make an agent that reads my calendar
    each morning" picked n8n 0.91 and no schedules, and was offered n8n or
    Zapier. When a timer drops n8n or Zapier, Cron Jobs is recommended in
    their place.
    """
    timer = TIMER_TOOL in (tools or []) or on_a_timer(text)
    ranked = sorted(((str(i), float(s)) for i, s in picks or []
                     if str(i) in APPS), key=lambda p: -p[1])
    dropped = False
    if timer:
        kept = [(i, s) for i, s in ranked
                if APPS[i].group != AUTOMATION_GROUP or _named(APPS[i], text)]
        dropped = len(kept) < len(ranked)
        ranked = kept
    have = set(connected or ())
    jev = dict(ranked)
    chosen = []
    for app_id, _score in ranked:
        if app_id in chosen:
            continue
        if len(chosen) >= MAX_APPS:
            break
        group = APPS[app_id].group
        if not group:
            chosen.append(app_id)
            continue
        # A choice is shown whole even past the cap: one side of it alone
        # is a recommendation pretending to be a comparison.
        members = [app_id] + [a.id for a in _APPS if a.group == group
                              and a.id != app_id and a.id not in chosen]
        # THE ONE THEY ALREADY HAVE LEADS. Ralph, 2026-11-17, with his n8n
        # API key on screen carrying every scope it offers: "it all have
        # access... though why the system recommend zappier". Jev had
        # scored the hosted paid one a hair higher, and `connected` was
        # written into the brief without ever being used to order, so the
        # assistant told somebody to go and get a second automation tool
        # while the first sat connected.
        #
        # Narrow on purpose. It reorders WITHIN a group, where both are
        # shown anyway, so nothing is added, nothing is removed and no
        # comparison is hidden: it decides only which one is named first.
        # The sort is stable, so with both connected or neither, Jev's
        # order stands, because then the message is all there is to go on.
        members.sort(key=lambda i: 0 if i in have else 1)
        chosen += members
    apps = []
    for app_id in chosen:
        a = APPS[app_id]
        apps.append({"id": a.id, "label": a.label,
                     "connected": a.id in have, "can": a.can,
                     "cannot": a.cannot, "group": a.group, "pros": a.pros,
                     "score": jev.get(app_id), "named": _named(a, text)})
    features = [FEATURES[t] for t in tools or [] if t in FEATURES]
    plat_ids = [i for i, _s in sorted(((str(i), float(s)) for i, s in picks or []
                                       if str(i) in PLATFORM), key=lambda p: -p[1])]
    # NEEDED, THEN PICK ONE (standup 2026-11-23): the app they named is
    # needed, and the part that does it automatically is one of n8n, Zapier
    # or the platform's own Automations, their choice, so Automations joins
    # even when Jev did not pick it. Not when one of the group is connected:
    # a choice already made is not offered again.
    choice = [i for i in chosen if APPS[i].group == AUTOMATION_GROUP]
    # No choice when it is already made: one of them connected, or named
    # ("use n8n to ..." is their pick, as Airtable named is needed). None
    # on a timer either, which Automations does not do, nor while the
    # assistant is making the automation itself (review 2026-11-24).
    if any(i in have or _named(APPS[i], text) for i in choice) \
            or timer \
            or PLATFORM["automations"].tool in (tools or []):
        choice = []
    if dropped and "cron_jobs" not in plat_ids:
        plat_ids.append("cron_jobs")
    if choice:
        choice.append("automations")
        if "automations" not in plat_ids:
            plat_ids.append("automations")
    # Publish's line already mentions Vercel, so both picked is Publish
    # alone unless they said Vercel ("put it online" scored Publish 0.95 and
    # Vercel 0.87, 2026-11-13).
    if "publish" in plat_ids and "deploy_vercel" in plat_ids \
            and "vercel" not in str(text or "").lower():
        plat_ids.remove("deploy_vercel")
    platform = [{"id": PLATFORM[i].id, "label": PLATFORM[i].label,
                 "how": PLATFORM[i].how,
                 "acting": bool(PLATFORM[i].tool)
                 and PLATFORM[i].tool in (tools or [])} for i in plat_ids]
    out = {"apps": apps, "features": features, "platform": platform,
           "skills": _skills(skills, pool, have), "choice": choice}
    share_deploy(out, out)
    return out


def share_deploy(p, other) -> bool:
    """When `p` recommends deploying (Publish or Deploy to Vercel), the
    apps in `other` whose connection that deploy uses lose their "cannot
    deploy" limit and are marked `deploying`. True when anything changed.

    Deploying is the App Builder's own (PLATFORM). The Vercel ACCOUNT's
    limit, "cannot deploy, publish or delete anything", is about reading
    the account, and said under "choose Deploy to your Vercel account" it
    contradicted the answer (live 2026-11-18), twice: from this plan, and
    from can_do's plan for the same message, which is why `other` may be a
    different plan. The Connect button stays: it is the same credential the
    deploy uses (routes_vercel reads tasks.user_connections, PR #235)."""
    if not p or not other:
        return False
    if not ({"publish", "deploy_vercel"}
            & {x.get("id") for x in p.get("platform") or []}):
        return False
    changed = False
    for a in other.get("apps") or []:
        if a.get("id") in DEPLOYS_WITH and not a.get("deploying"):
            a["cannot"] = ""
            a["deploying"] = True
            changed = True
    return changed


def _skills(skills, pool, have) -> list:
    """Skills Jev picked for the message, best first, at most MAX_SKILLS, each
    with the apps it needs that this person has not connected (skill_fit)."""
    import skill_fit
    out = []
    for name, _score in sorted(((str(n), float(s)) for n, s in skills or []),
                               key=lambda p: -p[1]):
        skill = (pool or {}).get(name)
        if not isinstance(skill, dict) or len(out) >= MAX_SKILLS:
            continue
        entry = {"name": name,
                 "description": " ".join(
                     str(skill.get("description") or "").split())[:240],
                 "missing": skill_fit.missing(skill, have)}
        # The best one's steps go in whole, as agent_skills does for an
        # agent's chosen skill. Left to the skills tool, the model read
        # build-a-workflow on one run of two (live 2026-11-23).
        if not out and str(skill.get("body") or "").strip():
            import agent_skills
            entry["body"] = str(skill["body"]).strip()[
                :agent_skills.MAX_SKILL_CHARS]
        out.append(entry)
    return out


def carried_skill(name, pool) -> dict | None:
    """The skill this chat was following, as a plan entry marked `carried`,
    with its steps; None when it is not in the pool or has no steps.

    Live 2026-11-27: build-a-workflow was picked for "automate my contact
    form" and its steps went in front of the assistant, but "use n8n", the
    message the skill says to start following it on, scored under the cut,
    and the answer said "webhook". Its apps were said on the turn it was
    picked, so `missing` is left empty rather than said again.
    """
    skill = (pool or {}).get(str(name or ""))
    if not isinstance(skill, dict):
        return None
    body = str(skill.get("body") or "").strip()
    if not body:
        return None
    import agent_skills
    return {"name": str(name),
            "description": " ".join(
                str(skill.get("description") or "").split())[:240],
            "missing": [], "body": body[:agent_skills.MAX_SKILL_CHARS],
            "carried": True}


def _skill_app_label(need: str) -> str:
    import skill_fit
    return skill_fit.LABELS.get(need, need)


def connected_line(connected) -> str:
    """What this person has connected in AIUI, as one line for the brief;
    "" when it is not known (None), never a guess either way.

    Live 2026-11-27 and replayed 2026-11-30: on a follow-up with no app
    picked the brief named no apps, and the answer said "Your n8n is
    connected" and "HubSpot and ClickUp are connected" from the tools it
    could see and old memories. Only Gmail, Calendar and Drive were."""
    if connected is None:
        return ""
    names = sorted(APPS[c].label if c in APPS else str(c)
                   for c in set(connected))
    # A tool is not a connection: n8n's and other apps' tools are listed for
    # everyone. Live 2026-11-30, with this line in front of it, one answer
    # of two still said "your n8n is connected" from its n8n tools.
    tools = (" Tools for an app are listed for you whether or not it is "
             "connected, so having a tool never means the app is connected.")
    if not names:
        return ("No app is connected in AIUI right now, whatever past chats "
                "or the tools you can see suggest; never say one is." + tools)
    said = (names[0] if len(names) == 1
            else ", ".join(names[:-1]) + " and " + names[-1])
    return ("Apps connected in AIUI right now: %s. No other app is connected, "
            "whatever past chats or the tools you can see suggest; never say "
            "one is." % said + tools)


def needs_assistant(p) -> bool:
    """True when something must be recommended: an app the person has not
    connected, something the platform does itself, or a ready-made skill.
    Everything else is already handled by the tool pick."""
    return bool(p) and (any(not a["connected"] for a in p.get("apps") or [])
                        or bool(p.get("platform")) or bool(p.get("skills")))


def brief(p) -> str:
    """The block put in front of the assistant: per app, connected or not,
    what IO can and cannot do, and for a choice the case for each side."""
    apps = (p or {}).get("apps") or []
    platform = (p or {}).get("platform") or []
    skills = (p or {}).get("skills") or []
    if not (apps or platform or skills):
        return ""
    lines = ["Separate from the account above: what fits what the person "
             "wants now (decided for this message):"]
    choice = list((p or {}).get("choice") or [])
    if platform:
        # A part of the choice is said in the choice line below.
        advise = [x for x in platform
                  if not x.get("acting") and x["id"] not in choice]
        doing = [x for x in platform if x.get("acting")]
        if advise:
            lines.append("The platform does this itself, so recommend it as "
                         "the straightforward way:")
            lines += ["- %s: %s" % (x["label"], x["how"]) for x in advise]
        if doing:
            lines.append("You are doing this now with your tools, so do it "
                         "rather than explain how: "
                         + ", ".join(x["label"] for x in doing) + ".")
        lines += list(dict.fromkeys(PLATFORM[x["id"]].rule for x in platform
                                    if PLATFORM[x["id"]].rule))
        # Not a word about where the button is: each description of it was
        # read back to the person (live 2026-11-18). Not when the only part
        # was moved into the choice line: there is no "it" left.
        if advise or doing:
            lines.append("Do not write a link to it, and do not mention a "
                         "button.")
    if choice:
        # Before the skill: live 2026-11-24 the build-a-workflow steps made
        # n8n the only way ("I cannot build this right now") while three
        # ways were offered under the answer (standup 2026-11-23).
        need = [a["label"] for a in apps if not a.get("group")]
        labels = [APPS[i].label for i in choice if i in APPS]
        line = ("Needed for this: %s. " % " and ".join(need)) if need else ""
        lines.append(
            line + "To do it automatically there is a choice of three, and "
            "the person picks: %s, or Automations (the platform's own: it "
            "runs one of their agents when something arrives at a web "
            "address or by email). Give the case for each in a sentence and "
            "let them choose. Do not pick one for them, and do not say it "
            "cannot be done because one of them is not connected."
            % ", ".join(labels))
    best = next((s for s in skills if s.get("body")), None)
    if best and best.get("carried"):
        lines.append("You were following the ready-made skill %s earlier in "
                     "this chat. If this message carries on with that job, "
                     "keep following its steps, between the lines:\n---\n%s"
                     "\n---" % (best["name"], best["body"]))
    elif best:
        lines.append("Follow the ready-made skill %s for this message. Its "
                     "steps, between the lines:\n---\n%s\n---"
                     % (best["name"], best["body"]))
        if best["missing"]:
            lines.append("It needs %s connected, which they have not." % (
                " and ".join(_skill_app_label(a) for a in best["missing"])))
    rest = [s for s in skills if s is not best]
    if rest:
        lines.append("Ready-made skills that fit (read one with the skills "
                     "tool and follow its steps):")
        for s in rest:
            line = "- %s: %s" % (s["name"], s["description"])
            if s["missing"]:
                line += " It needs %s connected, which they have not." % (
                    " and ".join(_skill_app_label(a) for a in s["missing"]))
            lines.append(line)
    if apps:
        lines.append("Apps, connected or not:")
    for a in apps:
        state = "connected" if a["connected"] else "not connected"
        line = "- %s (%s). IO can %s." % (a["label"], state, a["can"])
        if a["cannot"]:
            line += (" IO cannot yet %s, so do not offer to %s with it, "
                     "even once it is connected." % (a["cannot"], a["cannot"]))
        if a.get("deploying"):
            line += (" Connecting it is also what the App Builder's Deploy "
                     "to Vercel uses.")
        if a["pros"]:
            line += " " + a["pros"]
        lines.append(line)
    features = (p or {}).get("features") or []
    if features:
        lines.append("Platform features that need no connection:")
        lines += ["- " + f for f in features]
    lines.append(
        "Recommend the best fit for what they asked in a sentence and say "
        "why, even if they never heard of it. When two apps are a choice, "
        "give the case for each in a sentence and let them choose. If an app "
        "is not connected, tell them to connect it. Do not write a link, and "
        "do not mention a button. Never "
        "say IO can do something listed as what it cannot do yet.")
    return "\n".join(lines)


#: Words that mean the answer has already owned up to a limit, so the
#: service stays quiet rather than saying it again in a second voice.
#:
#: Deliberately loose. A false match costs the silence we had before, on
#: an answer that was probably honest anyway; a missed one costs a
#: sentence of mild repetition. The first version of this read "read-only"
#: alone, which is how one real reply phrased it and not how the next one
#: did.
_LIMIT_SAID = ("cannot", "can not", "can't", "cant ", "unable to",
               "not able to", "read-only", "read only", "no way to",
               "does not support", "doesn't support")


#: Words that, beside "button", describe our machinery rather than tell
#: the person what to press: "is added", and once that was reworded, "the
#: page shows ... under this answer" (both live, 2026-11-17 and -18).
_NARRATES = (r"\badd(?:ed|ing)\b|\bpage shows\b"
             r"|\bunder (?:this|my|your|the) (?:answer|message|reply)\b")

#: One sentence of an answer, as far as its end mark.
_SENTENCE = re.compile(r"[^.!?\n]+[.!?]*[ \t]*")


def _drop_button_talk(text: str) -> str:
    """`text` without a sentence that only announces our button ("A button
    is added below."). Live 2026-11-17, two of eight platform answers read
    our instruction back to the person, and an instruction is not a
    guarantee. Narrow on purpose: it needs "button" AND "added"/"adding",
    so "Press the Connect button below to hook it up" stays."""
    def keep(m):
        said = m.group(0)
        if re.search(r"\bbuttons?\b", said, re.I) and \
                re.search(_NARRATES, said, re.I):
            return ""
        return said
    out = _SENTENCE.sub(keep, str(text or ""))
    out = re.sub(r"[ \t]+\n", "\n", out)
    return re.sub(r"\n{3,}", "\n\n", out).rstrip()


def with_buttons(answer: str, p) -> str:
    """`answer` with a Connect button for every recommended app that is not
    connected, each at most once, and a one-line introduction for one the
    answer never named. Measured 2026-11-04: the model wrote "there's a
    Connect button above" and left the link out, so the service adds it.

    An app with a limit always gets the limit said, named or not. On the live
    site 2026-11-12 the model, with "IO cannot add or change rows yet" in its
    brief, still wrote "I'll be able to write rows into it once it is". The
    truth under a recommendation is the service's to state, not the model's.
    """
    answer = str(answer or "")
    low = answer.lower()
    lines, buttons = [], []
    apps = (p or {}).get("apps") or []
    # A CHOICE YOU HAVE ALREADY MADE IS NOT A CHOICE. Skipping a connected
    # app is right for one app on its own and backwards for a group: it
    # drops the side the person HAS and recommends the side they do not,
    # so "here are your two options" becomes "go and get the other one".
    #
    # Seen live 2026-11-17, with n8n connected and reading 32 of his
    # workflows in the same reply:
    #
    #     Recommended: Zapier, so IO can send data to a Zap you made,
    #     which starts it (it cannot create or change Zaps yet).
    #     [Connect Zapier]
    #
    # and n8n never mentioned. Somebody who already has an automation
    # tool connected does not need to be sold its competitor.
    settled = {a.get("group") for a in apps
               if a.get("connected") and a.get("group")}
    # NEEDED, THEN PICK ONE (standup 2026-11-23). Live 2026-11-24 "save my
    # website's form into Airtable automatically" showed four identical
    # buttons and "Recommended: Zapier" under an answer that said only n8n
    # would do. With a choice in the plan, the app they named gets its own
    # line and button, and the choice gets one line and its own row.
    choice = list((p or {}).get("choice") or [])
    # The limits of the choice go under the pick line, beside the buttons
    # they are about. Live 2026-11-24 they sat above "You need Airtable",
    # so what n8n cannot do came before what the person needs.
    needed, picks, pick_limits = [], [], []
    for a in apps:
        if a["connected"]:
            continue
        if a.get("group") and a["group"] in settled:
            continue
        app = APPS[a["id"]]
        if connect_href(app.id) in low:
            continue
        said = any(w in low for w in (app.label.lower(),) + app.says)
        if app.id in choice:
            if said and a["cannot"]:
                pick_limits.append("%s cannot yet %s."
                                   % (app.label, a["cannot"]))
            picks.append(_button(app))
            continue
        if choice and not a.get("group"):
            if a.get("named"):
                needed.append("You need %s, because you asked for it. %s"
                              % (app.label, _button(app)))
                if a["cannot"]:
                    needed.append("%s cannot yet %s." % (app.label, a["cannot"]))
            else:
                line = "Recommended: %s, so IO can %s" % (app.label, app.can)
                if a["cannot"]:
                    line += " (it cannot yet %s)" % a["cannot"]
                needed.append(line + ". " + _button(app))
            continue
        if not said:
            line = "Recommended: %s, so IO can %s" % (app.label, app.can)
            if a["cannot"]:
                line += " (it cannot yet %s)" % a["cannot"]
            lines.append(line + ".")
        elif a["cannot"]:
            # The LIMIT alone, because the answer already named the app and
            # described it. Measured on the live site 2026-11-13, two real
            # turns about Jira: the model wrote what it would be able to do
            # and the service then appended the same list in its own words,
            # the same thing twice in two voices. What the model gets wrong
            # is the limit, which is why this branch exists.
            # "cannot yet X", not "cannot X yet": a long limit put "yet" after
            # "...into a dropdown" (live, 2026-11-17).
            lines.append("%s cannot yet %s." % (app.label, a["cannot"]))
        buttons.append(_button(app))
    # THE LIMIT OF AN APP THEY HAVE. Everything above is about apps the
    # person has NOT connected, so the one app actually being used was the
    # one whose limit was never guaranteed. That is backwards: it is the
    # limit somebody is about to walk into.
    #
    # Seen live 2026-11-17, the same request run twice. Once: "my n8n
    # access is read-only: it can list workflows, read one, and view
    # recent runs, but not create or edit them." Then: "No IO test
    # workflow exists yet. If you build it in n8n ... I'll read it back",
    # never saying it COULD not, and the follow-up offered was "Could you
    # create the IO test workflow?", which it cannot do.
    #
    # Only under an answer ABOUT that app, and only when the answer did
    # not already say it: the same thing twice in two voices is what the
    # branch above was written to avoid.
    for a in apps:
        if not a["connected"]:
            continue
        app = APPS[a["id"]]
        if not a["cannot"]:
            continue
        if not any(w in low for w in (app.label.lower(),) + app.says):
            continue
        if any(m in low for m in _LIMIT_SAID):
            continue
        lines.append("%s cannot yet %s." % (app.label, a["cannot"]))
    # A skill that needs an app the person has not connected: that app's
    # button, the same one skill_fit draws for the skills answers.
    import skill_fit
    for s in (p or {}).get("skills") or []:
        for need in s.get("missing") or []:
            href = CONNECT + skill_fit.CONNECT_ID.get(need, need)
            button = "[%s](%s)" % (skill_fit.BUTTON.get(need, "Connect"), href)
            # Also not one a needed line or the pick row already carries.
            if href not in low and not any(
                    href in b for b in buttons + needed + picks):
                buttons.append(button)
    # What the platform does itself: how, in the service's words, unless the
    # answer already said it (2026-11-13: left alone, the model suggests
    # whatever host it read about).
    # And a button to the place where it is done, whatever the answer said:
    # one per place, since Publish and Vercel open the same window.
    # A part of the choice first, so a place it shares a page with (AI
    # Agents opens where Automations is set up) does not take its button.
    plat = sorted((p or {}).get("platform") or [],
                  key=lambda x: 0 if x["id"] in choice else 1)
    for x in plat:
        feat = PLATFORM[x["id"]]
        href = OPEN + feat.opens
        if x["id"] in choice:
            # No how-line: the pick line says it, and that line said
            # "webhook" to somebody who never automated anything.
            if feat.button and href not in low:
                picks.append("[%s](%s)" % (feat.button, href))
            continue
        if not x.get("acting") and not any(w in low for w in feat.says):
            lines.append(x["how"])
        if feat.button and href not in low \
                and not any(href in b for b in buttons + picks):
            buttons.append("[%s](%s)" % (feat.button, href))
    if not (buttons or needed or picks):
        return (answer.rstrip() + "\n\n" + "\n".join(lines)) if lines else answer
    answer = _drop_button_talk(answer)
    if choice:
        labels = [APPS[i].label if i in APPS else PLATFORM[i].label
                  for i in choice]
        rows = lines + needed + ([" ".join(buttons)] if buttons else [])
        rows.append("To do it automatically, pick one: %s or %s."
                    % (", ".join(labels[:-1]), labels[-1]))
        rows += pick_limits
        if picks:
            rows.append(" ".join(picks))
        return answer.rstrip() + "\n\n" + "\n".join(rows)
    # The buttons go last, together on one line: one paragraph, so they sit
    # side by side. One per line stacked them, touching (live, 2026-11-12).
    return answer.rstrip() + "\n\n" + "\n".join(lines + [" ".join(buttons)])


def already_offered(messages, turns: int = 6, skill_names=()) -> set:
    """Apps whose Connect button one of the assistant's recent replies already
    carries. Measured live 2026-11-12: after Airtable was recommended,
    "thanks!" scored Airtable 0.94 with the exchange as context, so without
    this the button came back under every follow-up. Only the assistant's
    own messages count: a person pasting a link is not an offer made.

    Also the platform's own features whose how-to a reply already gave, and
    any of `skill_names` a reply already named (2026-11-13)."""
    out = set()
    for m in list(messages or [])[-(turns + 1):-1]:
        if not isinstance(m, dict) or m.get("role") != "assistant":
            continue
        said = str(m.get("content") or "").lower()
        out |= {i for i in APPS if connect_href(i) in said}
        # A reply that said "publish" at all: in the usual case the model
        # writes "click Publish" itself, the how-line is never added, and
        # matching only that line re-offered Publish on every follow-up
        # (review 2026-11-13).
        # Its own words or its OWN button: several parts open one page
        # (App Builder, Publish, Vercel; AI Agents, Automations), and the
        # page alone counted all of them as offered (review 2026-11-17).
        out |= {i for i, x in PLATFORM.items()
                if any(w in said for w in x.says)
                or (x.button and ("[%s](%s)" % (x.button, OPEN + x.opens)).lower()
                    in said)}
    return out | skills_offered(messages, skill_names, turns)


def skills_offered(messages, names, turns: int = 6) -> set:
    """Skill names a recent assistant reply already offered. Strict, because
    a bare substring suppressed `spreadsheet` under any reply about a
    spreadsheet (review 2026-11-13): a hyphenated name as written, or a
    one-word name followed by "skill" or in backticks."""
    out = set()
    for m in list(messages or [])[-(turns + 1):-1]:
        if not isinstance(m, dict) or m.get("role") != "assistant":
            continue
        said = str(m.get("content") or "").lower()
        for name in names or ():
            n = str(name).lower()
            if not n:
                continue
            if ("-" in n and n in said) or (n + " skill") in said \
                    or ("`" + n + "`") in said:
                out.add(str(name))
    return out
