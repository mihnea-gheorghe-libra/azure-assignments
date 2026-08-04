"""The hosted agent — the same persona, living in Azure AI Foundry Agent Service.

Difference from local_agent.py, in one sentence: there, your process owns the
loop; here, Azure owns it. You create an *agent* (a stored definition), open a
*thread* (a conversation), add a message, and start a *run* — the platform
executes it, calls any tools the agent is allowed to use, and writes the answer
back into the thread.

We talk to the Agent Service over **plain REST**, with an Entra token, rather than
through an SDK. Two reasons, both deliberate:

  * it is exactly the protocol the session pages teach and the shell scripts in
    scripts/azure/ use — four HTTP calls, no hidden machinery;
  * the SDK surface for agents is still moving, and pinning our teaching material
    to a preview API shape would age badly.

Requires:  AZURE_AI_PROJECT_ENDPOINT   (Foundry portal → your project → Overview)
           AZURE_AI_AUTH=identity      (the Agent Service refuses API keys)
           an identity with the Azure AI User role on the project
"""
from __future__ import annotations

import time

import httpx

from ..config import settings
from .local_agent import AgentReply, build_user_prompt
from .persona import Persona

API_VERSION = "2025-05-01"
TIMEOUT = 60.0
SCOPE = "https://ai.azure.com/.default"

# A Foundry project exposes TWO agent surfaces, and they are separate catalogues:
#
#   /assistants  (API_VERSION)         the Agent Service we run against — threads,
#                                      messages and runs. This is what invokes.
#   /agents      (API_VERSION_PORTAL)  the newer surface the Foundry portal lists
#                                      under "Agents" when New Foundry is on. It
#                                      stores versioned definitions.
#
# An agent created on one does NOT appear on the other. So a deploy publishes to
# both: /assistants so our code can run it, /agents so you can see it in the portal.
API_VERSION_PORTAL = "v1"


class FoundryUnavailable(Exception):
    """Raised with an instructive message when the hosted lane cannot be used."""


# --- plumbing -----------------------------------------------------------------

def _require_config() -> None:
    if not settings.azure_ai_project_endpoint:
        raise FoundryUnavailable(
            "AZURE_AI_PROJECT_ENDPOINT is not set. Copy it from the Foundry portal "
            "(your project → Overview → project endpoint) into .env. "
            "See the Session 4 page, 'Deploying the agent to Foundry'."
        )
    if settings.azure_ai_auth.lower() == "key":
        raise FoundryUnavailable(
            "The Agent Service requires Microsoft Entra authentication — API keys are "
            "not accepted. Two ways to provide an identity:\n"
            "  • running on your machine: set AZURE_AI_AUTH=identity and run `az login`;\n"
            "  • running in a container: give it a service principal — set "
            "AZURE_CLIENT_ID, AZURE_CLIENT_SECRET and AZURE_TENANT_ID in .env, plus "
            "DOCKER_AZURE_AI_AUTH=identity. DefaultAzureCredential picks those up first, "
            "so the same code works with no `az login` present.\n"
            "In Azure itself the container would use a managed identity and need no "
            "secret at all. See the backend README, 'Identity inside a container'."
        )


def _token() -> str:
    _require_config()
    try:
        from azure.identity import DefaultAzureCredential
    except ImportError as e:                     # pragma: no cover
        raise FoundryUnavailable("azure-identity is not installed — run: uv sync") from e
    try:
        return DefaultAzureCredential().get_token(SCOPE).token
    except Exception as e:
        raise FoundryUnavailable(
            f"Could not acquire an Entra token for the Agent Service: {e}. "
            f"Run `az login` in the terminal that started this app."
        ) from e


def _call(method: str, path: str, json: dict | None = None,
          api_version: str = API_VERSION, allow: tuple[int, ...] = (),
          params: dict | None = None) -> dict:
    """One request to the project endpoint. `allow` lists status codes to return
    rather than raise on — used to detect "already exists" without an exception.

    Query parameters go in `params`, never in `path`. httpx *replaces* a URL's
    query string with whatever `params` holds rather than merging, so a `?limit=`
    written into the path was silently dropped and every request went out as the
    bare endpoint. That is what made the agent listing look unpaginated: `limit`
    and `after` were discarded, so every page was page one.
    """
    base = settings.azure_ai_project_endpoint.rstrip("/")
    url = f"{base}/{path.lstrip('/')}"
    headers = {"Authorization": f"Bearer {_token()}", "Content-Type": "application/json"}
    query = {"api-version": api_version, **(params or {})}
    response = httpx.request(method, url, params=query,
                             headers=headers, json=json, timeout=TIMEOUT)
    if response.status_code >= 400 and response.status_code not in allow:
        raise FoundryUnavailable(
            f"Agent Service returned HTTP {response.status_code} for {method} {path}: "
            f"{response.text[:300]}"
        )
    body = response.json() if response.content else {}
    if isinstance(body, dict):
        body["_status"] = response.status_code
    return body


# --- the portal surface (/agents) ---------------------------------------------

def list_portal() -> list[dict]:
    """Agents as the Foundry portal lists them. Separate catalogue from /assistants."""
    data = _call("GET", "agents", api_version=API_VERSION_PORTAL)
    out: list[dict] = []
    for a in data.get("data", []):
        latest = (a.get("versions") or {}).get("latest") or {}
        definition = latest.get("definition") or {}
        out.append({
            "name": a.get("name") or a.get("id"),
            "state": a.get("state"),
            "model": definition.get("model"),
            "version": latest.get("version"),
        })
    return out


def deploy_portal(persona: Persona, model: str | None = None) -> dict:
    """Publish the persona to the surface the portal shows.

    Creating twice is a conflict, so an existing agent gets a new *version*
    instead — which is also what the portal's own version history displays.
    """
    model = model or settings.azure_ai_chat_deployment
    definition = {
        "kind": "prompt",
        "model": model,
        "instructions": persona.system_prompt(grounded=True),
    }

    created = _call("POST", "agents", {"name": persona.name, "definition": definition},
                    api_version=API_VERSION_PORTAL, allow=(409,))
    if created.get("_status") != 409:
        return {"action": "created", "name": persona.name, "model": model}

    _call("POST", f"agents/{persona.name}/versions", {"definition": definition},
          api_version=API_VERSION_PORTAL)
    return {"action": "new version", "name": persona.name, "model": model}


def delete_portal(name: str) -> bool:
    _call("DELETE", f"agents/{name}", api_version=API_VERSION_PORTAL)
    return True


# --- capability probe ----------------------------------------------------------

def availability() -> dict:
    """Can we ask Foundry anything at all? Distinguishes "no agents" from "cannot ask".

    The console needs exactly this: under key authentication the Agent Service
    refuses to answer, so hosted state is genuinely *unknown* — and reporting
    "not deployed" would be a guess.
    """
    try:
        _call("GET", "assistants")
        return {"available": True, "reason": None}
    except FoundryUnavailable as e:
        return {"available": False, "reason": str(e)}
    except Exception as e:                       # noqa: BLE001
        return {"available": False, "reason": f"{type(e).__name__}: {e}"}


# --- agent definitions ---------------------------------------------------------

# The Agent Service returns 20 agents per page and caps `limit` at 100 — asking
# for more is silently ignored. Pages are walked to exhaustion because this
# project is *shared*: a classroom deploys into one Foundry project, it passed
# twenty agents, and a single unpaginated call then reported everyone's agent
# after the twentieth as "not deployed". That is a wrong answer, not a partial
# one — /agents claimed a deployed persona was local-only, and the console
# greyed out the Foundry lane for an agent that was running fine in Azure.
PAGE_SIZE = 100
MAX_PAGES = 50          # ~5,000 agents; a stop so a bad cursor cannot loop forever


def list_hosted() -> list[dict]:
    """Every agent in the project — whatever created it: our scripts, an SDK, or
    somebody clicking in the portal.

    *Every* one: the listing is paginated, and stopping at the first page is how
    an agent that exists reads as an agent that does not.
    """
    out: list[dict] = []
    seen: set[str] = set()
    cursor: str | None = None
    for _ in range(MAX_PAGES):
        params = {"limit": PAGE_SIZE}
        if cursor:
            params["after"] = cursor
        data = _call("GET", "assistants", params=params)
        page = data.get("data", [])
        for a in page:
            # Belt and braces: if a cursor ever stops advancing again, the listing
            # degrades to "fewer agents than exist", never to the same agent twice.
            if a.get("id") in seen:
                continue
            seen.add(a.get("id"))
            instructions = a.get("instructions") or ""
            out.append({
                "agent_id": a.get("id"),
                "name": a.get("name") or a.get("id"),
                "model": a.get("model"),
                "description": a.get("description"),
                "created_at": a.get("created_at"),
                "instructions_preview": instructions[:300],
            })
        # `last_id` is the cursor for the next page. Guard on it as well as on
        # has_more: a truthy has_more with no cursor would otherwise re-request
        # page one until MAX_PAGES ran out.
        if not data.get("has_more") or not page:
            break
        next_cursor = data.get("last_id") or page[-1].get("id")
        if not next_cursor or next_cursor == cursor:
            break
        cursor = next_cursor
    return out


def find_hosted(name: str) -> dict | None:
    for agent in list_hosted():
        if agent["name"] == name:
            return agent
    return None


def delete_hosted(agent_id: str) -> bool:
    _call("DELETE", f"assistants/{agent_id}")
    return True


def deploy(persona: Persona, model: str | None = None) -> dict:
    """Create (or update) the hosted agent from a persona file. Returns its id.

    Run this once per persona — or after editing the JSON — via
    `python scripts/deploy_agent.py <persona>`, POST /agents/{name}/deploy, or
    scripts/azure/03-create-agent.
    """
    model = model or settings.azure_ai_chat_deployment
    instructions = persona.system_prompt(grounded=True)
    body = {
        "model": model,
        "name": persona.name,
        "description": persona.description,
        "instructions": instructions,
    }

    existing = find_hosted(persona.name)
    if existing:
        agent = _call("POST", f"assistants/{existing['agent_id']}", body)
        action = "updated"
    else:
        agent = _call("POST", "assistants", body)
        action = "created"

    # Mirror onto the surface the portal lists, so the agent is visible there too.
    # This is presentation only — running still goes through /assistants — so a
    # failure here is reported, not raised.
    try:
        portal = deploy_portal(persona, model)
    except Exception as e:                       # noqa: BLE001
        portal = {"action": "failed", "error": str(e)[:200]}

    return {
        "action": action,
        "agent_id": agent.get("id"),
        "name": persona.name,
        "model": model,
        "portal": portal,
        "instructions_preview": instructions[:280],
    }


# --- running -------------------------------------------------------------------

def run(
    persona: Persona,
    question: str,
    chunks: list[dict] | None = None,
    agent_id: str | None = None,
) -> AgentReply:
    """Invoke the hosted agent for this persona.

    Resolution order for the agent id: an explicit argument, then an agent in the
    project whose name matches the persona, then FOUNDRY_AGENT_ID from .env.
    """
    if not agent_id:
        match = find_hosted(persona.name)
        agent_id = match["agent_id"] if match else settings.foundry_agent_id
    if not agent_id:
        raise FoundryUnavailable(
            f"No hosted agent named '{persona.name}' exists in this project. "
            f"Deploy it first — POST /agents/{persona.name}/deploy, or "
            f"`python scripts/deploy_agent.py {persona.name}`."
        )
    return _run_thread(agent_id, persona.name, question, chunks or [])


def run_hosted(agent: dict, question: str, chunks: list[dict] | None = None) -> AgentReply:
    """Invoke a hosted agent that has no local persona file — its instructions
    live in Foundry, so there is nothing to compose on our side."""
    return _run_thread(agent["agent_id"], agent["name"], question, chunks or [])


def _run_thread(agent_id: str, persona_name: str, question: str, chunks: list[dict]) -> AgentReply:
    """The Agent Service protocol, in four calls."""
    user = build_user_prompt(question, chunks)

    thread = _call("POST", "threads", {})                                    # 1 open
    thread_id = thread["id"]
    _call("POST", f"threads/{thread_id}/messages",
          {"role": "user", "content": user})                                 # 2 ask
    run_obj = _call("POST", f"threads/{thread_id}/runs",
                    {"assistant_id": agent_id})                              # 3 execute

    deadline = time.time() + 180
    while run_obj.get("status") in ("queued", "in_progress", "requires_action"):
        if time.time() > deadline:
            raise FoundryUnavailable(
                f"The run was still '{run_obj.get('status')}' after 180 seconds. "
                f"The first call to a newly created agent is often slow; try again. "
                f"If it persists, check the run in the Foundry portal."
            )
        time.sleep(0.8)
        run_obj = _call("GET", f"threads/{thread_id}/runs/{run_obj['id']}")

    if run_obj.get("status") != "completed":
        raise FoundryUnavailable(
            f"The run ended as '{run_obj.get('status')}': {run_obj.get('last_error') or 'no detail'}"
        )

    messages = _call("GET", f"threads/{thread_id}/messages")                 # 4 read
    answer = ""
    for message in messages.get("data", []):
        if message.get("role") != "assistant":
            continue
        for part in message.get("content", []):
            text = (part.get("text") or {}).get("value")
            if text:
                answer = text
                break
        if answer:
            break

    usage = run_obj.get("usage") or {}
    return AgentReply(
        text=answer or "(the run produced no assistant message)",
        mode="foundry",
        persona=persona_name,
        system_prompt="(stored in Foundry with the agent definition)",
        prompt_sent=user,
        provider="azure-foundry-agent",
        model=run_obj.get("model") or settings.azure_ai_chat_deployment,
        prompt_tokens=usage.get("prompt_tokens"),
        completion_tokens=usage.get("completion_tokens"),
    )
