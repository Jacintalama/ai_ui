# Could people add MCP servers with Open WebUI's own screen?

2026-12-01. Research for the standup idea: Open WebUI already lets an admin
add an MCP server with its address and sign-in (a token, or OAuth). Could
regular users get that same screen, one set of servers per person, so the
Open WebUI team maintains the sign-in code instead of us?

Everything below was read from the code of the Open WebUI that runs live
(version 0.12.0) and from its live settings, on 2026-12-01.

## What Open WebUI has

**1. Servers an admin adds** (Admin Settings, External Tools; stored as
`tool_server.connections`).

- Each server is OpenAPI or MCP (`ToolServerConnection.type`).
- An MCP server can use OAuth 2.1 sign-in (`auth_type` `oauth_2.1` or
  `oauth_2.1_static`), and then **each person signs in with their own
  account** (`utils/oauth.py`, a client per server, `mcp:<server id>`).
- Each server can be shared with chosen users or groups
  (`has_connection_access`). With no grants it is admin-only.
- Only an admin can add, change or test one: every `/tool_servers` route
  needs `get_admin_user` (`routers/configs.py`).
- Live today: one server, our own mcp-proxy (OpenAPI, signed in by
  session). No MCP server has been added this way.

**2. Servers a user adds** ("direct tool servers").

- Behind a permission, `features.direct_tool_servers`. It is **off** live,
  and off by default (`USER_PERMISSIONS_FEATURES_DIRECT_TOOL_SERVERS`).
- The person's **browser** fetches the server's tool list and makes the
  calls. The chat request carries them as `tool_servers` and Open WebUI
  marks them `direct: True`, "client side tools"
  (`utils/middleware.py`). There is no server-side MCP client for them.

## Why neither reaches our platform's chat and agents

Both kinds of server are used only by Open WebUI's own chat loop, when a
person picks an ordinary model. Our platform does not run there:

- The main chat, **Auto (Free)**, is our pipe. It sends the message to the
  tasks service and never passes Open WebUI's tools on
  (`auto_router_pipe.py` does not read `__tools__`).
- **Agents, cron jobs, automations, Discord** all run in the tasks service,
  whose tools come from our mcp-proxy.

So a server added in Open WebUI's screen, by an admin or a user, would not
reach Auto, agents, cron jobs, automations or Discord. A server added in
our "Add your own MCP server" (PR #301, sign-in added 2026-11-30) reaches
all of them.

Making the tasks service read Open WebUI's servers and each person's
Open WebUI sign-in would tie us to Open WebUI's internal tables and their
encrypted tokens, which change between releases. That is a bigger thing to
maintain than the sign-in code it would replace.

## Options

| Option | Effort | Reaches Auto, agents, cron, Discord | Who maintains sign-in |
|---|---|---|---|
| A. Keep our own "Add your own MCP server" (live) | none | Yes | Us (`own_mcp_oauth.py`) |
| B. Turn on Open WebUI's user servers | one setting | No: browser only, ordinary models only | Open WebUI |
| C. Admin adds popular MCP servers in Open WebUI with OAuth, users sign in | small | No | Open WebUI |
| D. Teach the tasks service to read Open WebUI's servers and tokens | large | Yes | Shared, tied to Open WebUI's internals |

## Recommendation

1. Keep A as the way people add MCP servers. It is the only option that
   works in the main chat, agents, cron jobs and Discord.
2. Follow the standup's other point, which matters more for non-technical
   people: **default connections first**. Put the popular vendor MCP servers
   behind a one-click Connect card, the way Notion already works since
   2026-11-30 (sign in, nothing to type), so nobody has to know a server
   address. "Add your own MCP server" stays for the technical few.
3. Do not turn on B or C. They would add a second place to add servers that
   only works when someone picks an ordinary model.
4. Look again if Open WebUI adds server-side MCP servers per user. That
   would make option D smaller, but it isn't in 0.12.0.

## Questions to decide

- Which vendor MCP servers get a one-click Connect card next?
- Is Option A's sign-in code acceptable to maintain, given Notion already
  uses it?
