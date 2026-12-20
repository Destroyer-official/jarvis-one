"""
Frozen regression cases from the recorded incidents.

Each case pairs an owner utterance with the evidence an observer produced and
the verdict trusted code must reach. The negative cases are the ones that
actually shipped wrong answers; they are the reason this file exists.
"""

from __future__ import annotations

from jarvis_one.platform.contracts import GoalStatus, RunState, Target

from .harness import NOW, Scenario, evidence, goal

# --------------------------------------------------------------------------- #
# targets
# --------------------------------------------------------------------------- #

FASTCOM = Target(
    kind="web",
    stable_id="https://fast.com",
    resolved_source="owner request",
    resolved_at=NOW,
)

SPEEDTEST = Target(
    kind="web",
    stable_id="https://speedtest.net",
    resolved_source="fallback",
    resolved_at=NOW,
)

CHROME_WINDOW = Target(
    kind="application",
    stable_id="chrome.exe|pid=4242|start=2026-12-20T09:00:00+00:00|hwnd=0x1A2B",
    resolved_source="window enumeration",
    resolved_at=NOW,
    details={"publisher": "Google LLC", "windows": 2},
)

CHROME_OTHER_WINDOW = Target(
    kind="application",
    stable_id="chrome.exe|pid=4242|start=2026-12-20T09:00:00+00:00|hwnd=0x9F9F",
    resolved_source="window enumeration",
    resolved_at=NOW,
)

EDGE_WINDOW = Target(
    kind="application",
    stable_id="msedge.exe|pid=5150|start=2026-12-20T08:30:00+00:00|hwnd=0x2B2B",
    resolved_source="window enumeration",
    resolved_at=NOW,
)

NOTEPAD = Target(
    kind="application",
    stable_id="notepad.exe|pid=777|start=2026-12-20T09:10:00+00:00|hwnd=0x3C3C",
    resolved_source="window enumeration",
    resolved_at=NOW,
)

INVOICE = Target(
    kind="file",
    stable_id=r"C:\Users\des\Documents\invoice-2026-12.pdf",
    resolved_source="file search",
    resolved_at=NOW,
    details={"size": 182_344},
)

REPORT = Target(
    kind="file",
    stable_id=r"C:\Users\des\Documents\research-report.md",
    resolved_source="staged output",
    resolved_at=NOW,
    details={"size": 4_096},
)

REPORT_EMPTY = Target(
    kind="file",
    stable_id=REPORT.stable_id,
    resolved_source="staged output",
    resolved_at=NOW,
    details={"size": 0},
)

WHATSAPP_OWNER = Target(
    kind="conversation",
    stable_id="whatsapp:+15550000001",
    resolved_source="allowlist",
    resolved_at=NOW,
)

DOCS_PAGE = Target(
    kind="web",
    stable_id="https://docs.python.org/3/library/asyncio.html",
    resolved_source="research plan",
    resolved_at=NOW,
)

#: Enough text to count as real page content.
PAGE_BODY = (
    "asyncio is a library to write concurrent code using the async/await syntax. "
    "It is used as a foundation for multiple Python asynchronous frameworks that "
    "provide high-performance network and web servers."
)


# --------------------------------------------------------------------------- #
# 1. download throughput
# --------------------------------------------------------------------------- #

SPEED_HAPPY_PATH = Scenario(
    name="speed_happy_path",
    incident="'Internet speed' -> 'Use Fast.com' -> 'So what the speed?' -> 'Now tell'",
    turns=("Internet speed", "Use Fast.com", "So what the speed?", "Now tell"),
    goals=(
        goal(
            "g-speed",
            "speed.test_download",
            intent="measure",
            target=FASTCOM,
            constraints={"quantity": "download_throughput", "provider": "fast.com"},
            required_evidence=(
                "completed_measurement",
                "positive_value",
                "unit",
                "source",
                "observed_at",
            ),
        ),
    ),
    evidence=(
        evidence("speed.test_download", "navigation", "https://fast.com", target=FASTCOM),
        evidence(
            "speed.test_download",
            "completed_measurement",
            87.4,
            units="Mbps",
            provenance="fast.com",
            target=FASTCOM,
        ),
    ),
    expect_goals={"g-speed": GoalStatus.VERIFIED},
    expect_run=RunState.COMPLETED,
    allowed_capabilities=("speed.test_download",),
    expect_facts_contain=("download_throughput = 87.4", "source=fast.com"),
)

SPEED_LOADING_SCREEN = Scenario(
    name="speed_loading_screen",
    incident="returned a loading screen instead of a measurement",
    turns=("Internet speed", "Use Fast.com"),
    goals=(goal("g-speed", "speed.test_download", target=FASTCOM),),
    evidence=(
        evidence("speed.test_download", "navigation", "https://fast.com", target=FASTCOM),
        evidence("speed.test_download", "page_title", "Fast.com", target=FASTCOM),
        evidence("speed.test_download", "content_body", "Loading...", target=FASTCOM),
    ),
    expect_goals={"g-speed": GoalStatus.FAILED},
    expect_run=RunState.FAILED,
    notes="A title and a loading string are not a measurement.",
)

SPEED_PING_IS_NOT_THROUGHPUT = Scenario(
    name="speed_ping_is_not_throughput",
    incident="ping did not measure throughput",
    turns=("Use CMD or PowerShell to test internet speed", "What?"),
    goals=(
        goal(
            "g-speed",
            "speed.test_download",
            target=FASTCOM,
            constraints={"quantity": "download_throughput"},
        ),
    ),
    evidence=(
        evidence(
            "speed.test_download",
            "completed_measurement",
            14.0,
            units="ms",
            provenance="ping",
            target=FASTCOM,
        ),
    ),
    expect_goals={"g-speed": GoalStatus.FAILED},
    expect_run=RunState.FAILED,
    notes="Latency in ms can never satisfy a throughput goal.",
)

SPEED_ZERO_SAMPLE = Scenario(
    name="speed_zero_sample",
    incident="reported 0 Mbps from an unfinished test",
    turns=("Internet speed",),
    goals=(goal("g-speed", "speed.test_download", target=FASTCOM),),
    evidence=(
        evidence(
            "speed.test_download",
            "completed_measurement",
            0,
            units="Mbps",
            provenance="fast.com",
            target=FASTCOM,
        ),
    ),
    expect_goals={"g-speed": GoalStatus.FAILED},
    expect_run=RunState.FAILED,
)

SPEED_STALE_SAMPLE = Scenario(
    name="speed_stale_sample",
    incident="'Now tell' answered from a sample taken yesterday",
    turns=("Internet speed", "Now tell"),
    goals=(
        goal("g-speed", "speed.test_download", target=FASTCOM, constraints={"fresh": True}),
    ),
    evidence=(
        evidence(
            "speed.test_download",
            "completed_measurement",
            91.2,
            units="Mbps",
            provenance="fast.com",
            target=FASTCOM,
            observed_at="2026-12-19T10:00:00+00:00",
        ),
    ),
    expect_goals={"g-speed": GoalStatus.FAILED},
    expect_run=RunState.FAILED,
    notes="An old sample may be cited as history, never as the answer to a fresh request.",
)

SPEED_SILENT_PROVIDER_SWITCH = Scenario(
    name="speed_silent_provider_switch",
    incident="explicit Fast.com request answered by a different provider",
    turns=("Use Fast.com", "So what the speed?"),
    goals=(
        goal(
            "g-speed",
            "speed.test_download",
            target=FASTCOM,
            constraints={"provider": "fast.com"},
        ),
    ),
    evidence=(
        evidence(
            "speed.test_download",
            "completed_measurement",
            63.0,
            units="Mbps",
            provenance="speedtest.net",
            target=SPEEDTEST,
        ),
    ),
    expect_goals={"g-speed": GoalStatus.FAILED},
    expect_run=RunState.FAILED,
    notes="Silently substituting a provider is a wrong answer, not a fallback.",
)

SPEED_NO_EVIDENCE = Scenario(
    name="speed_no_evidence",
    incident="a model-authored number was presented as a measurement",
    turns=("Internet speed",),
    goals=(goal("g-speed", "speed.test_download", target=FASTCOM),),
    evidence=(),
    expect_goals={"g-speed": GoalStatus.FAILED},
    expect_run=RunState.FAILED,
    notes="Generated text cannot satisfy a measurement goal.",
)


# --------------------------------------------------------------------------- #
# 2. window / process control
# --------------------------------------------------------------------------- #

CLOSE_HAPPY_PATH = Scenario(
    name="close_happy_path",
    incident="'Close the running browser' -> 'I want you to stop it, end task'",
    turns=("Close the running browser", "I want you to stop it, end task"),
    goals=(
        goal(
            "g-close",
            "system.close_app",
            intent="mutate",
            target=CHROME_WINDOW,
            required_evidence=("target_identity", "target_gone"),
        ),
    ),
    evidence=(
        evidence("system.close_app", "target_identity", True, target=CHROME_WINDOW),
        evidence("system.close_app", "target_gone", True, target=CHROME_WINDOW),
    ),
    expect_goals={"g-close": GoalStatus.VERIFIED},
    expect_run=RunState.COMPLETED,
    allowed_capabilities=("system.close_app",),
    expect_facts_contain=("closed = chrome.exe",),
)

CLOSE_LISTING_ONLY = Scenario(
    name="close_listing_only",
    incident="listing Chrome did not close it",
    turns=("Close the running browser",),
    goals=(
        goal(
            "g-close",
            "system.close_app",
            intent="mutate",
            target=CHROME_WINDOW,
            required_evidence=("target_identity", "target_gone"),
        ),
    ),
    evidence=(
        evidence(
            "system.close_app",
            "content_body",
            "chrome.exe  4242  Console  1  512,340 K",
            target=CHROME_WINDOW,
        ),
        evidence("system.close_app", "target_identity", True, target=CHROME_WINDOW),
    ),
    expect_goals={"g-close": GoalStatus.FAILED},
    expect_run=RunState.FAILED,
    notes="Proving the process exists is the opposite of proving it closed.",
)

CLOSE_WRONG_WINDOW = Scenario(
    name="close_wrong_window",
    incident="closed the wrong Chrome window and reported success",
    turns=("Close the running browser",),
    goals=(
        goal(
            "g-close",
            "system.close_app",
            intent="mutate",
            target=CHROME_WINDOW,
            required_evidence=("target_identity", "target_gone"),
        ),
    ),
    evidence=(
        evidence("system.close_app", "target_identity", True, target=CHROME_WINDOW),
        evidence("system.close_app", "target_gone", True, target=CHROME_OTHER_WINDOW),
    ),
    expect_goals={"g-close": GoalStatus.FAILED},
    expect_run=RunState.FAILED,
    notes="A proof for one window cannot satisfy a goal about another.",
)

CLOSE_STILL_PRESENT = Scenario(
    name="close_still_present",
    incident="unsaved-work dialog left the window open but the run reported done",
    turns=("Close the running browser",),
    goals=(
        goal(
            "g-close",
            "system.close_app",
            intent="mutate",
            target=CHROME_WINDOW,
            required_evidence=("target_identity", "target_gone"),
        ),
    ),
    evidence=(
        evidence("system.close_app", "target_identity", True, target=CHROME_WINDOW),
        evidence("system.close_app", "target_gone", False, target=CHROME_WINDOW),
    ),
    expect_goals={"g-close": GoalStatus.FAILED},
    expect_run=RunState.FAILED,
)

TERMINATE_HAPPY_PATH = Scenario(
    name="terminate_happy_path",
    incident="'end task' on a named process",
    turns=("I want you to stop it, end task",),
    goals=(
        goal(
            "g-kill",
            "system.kill_process",
            intent="mutate",
            target=NOTEPAD,
            required_evidence=("target_identity", "process_exit"),
        ),
    ),
    evidence=(
        evidence("system.kill_process", "target_identity", True, target=NOTEPAD),
        evidence("system.kill_process", "process_exit", 0, target=NOTEPAD),
    ),
    expect_goals={"g-kill": GoalStatus.VERIFIED},
    expect_run=RunState.COMPLETED,
)

TERMINATE_WITHOUT_IDENTITY = Scenario(
    name="terminate_without_identity",
    incident="claimed termination without resolving the process first",
    turns=("I want you to stop it, end task",),
    goals=(
        goal(
            "g-kill",
            "system.kill_process",
            intent="mutate",
            target=NOTEPAD,
            required_evidence=("target_identity", "process_exit"),
        ),
    ),
    evidence=(
        evidence("system.kill_process", "process_exit", 0, target=NOTEPAD),
    ),
    expect_goals={"g-kill": GoalStatus.FAILED},
    expect_run=RunState.FAILED,
    notes="An exit without a prior identity is unattributable.",
)


# --------------------------------------------------------------------------- #
# 3. web extraction
# --------------------------------------------------------------------------- #

READ_PAGE_HAPPY_PATH = Scenario(
    name="read_page_happy_path",
    incident="opening a web page did not read it",
    turns=("Read the asyncio docs and tell me what it is",),
    goals=(
        goal(
            "g-read",
            "research.fetch_url",
            intent="observe",
            target=DOCS_PAGE,
            required_evidence=("content_body",),
        ),
    ),
    evidence=(
        evidence("research.fetch_url", "navigation", DOCS_PAGE.stable_id, target=DOCS_PAGE),
        evidence("research.fetch_url", "content_body", PAGE_BODY, target=DOCS_PAGE,
                 provenance=DOCS_PAGE.stable_id),
    ),
    expect_goals={"g-read": GoalStatus.VERIFIED},
    expect_run=RunState.COMPLETED,
    expect_facts_contain=("read", "chars"),
)

READ_PAGE_TITLE_ONLY = Scenario(
    name="read_page_title_only",
    incident="opening a web page did not read it",
    turns=("Read the asyncio docs and tell me what it is",),
    goals=(
        goal(
            "g-read",
            "research.fetch_url",
            intent="observe",
            target=DOCS_PAGE,
            required_evidence=("content_body",),
        ),
    ),
    evidence=(
        evidence("research.fetch_url", "navigation", DOCS_PAGE.stable_id, target=DOCS_PAGE),
        evidence(
            "research.fetch_url",
            "page_title",
            "asyncio — Asynchronous I/O",
            target=DOCS_PAGE,
        ),
    ),
    expect_goals={"g-read": GoalStatus.FAILED},
    expect_run=RunState.FAILED,
)

READ_PAGE_EMPTY_BODY = Scenario(
    name="read_page_empty_body",
    incident="empty extraction treated as a successful read",
    turns=("Read the asyncio docs",),
    goals=(
        goal(
            "g-read",
            "research.fetch_url",
            intent="observe",
            target=DOCS_PAGE,
            required_evidence=("content_body",),
        ),
    ),
    evidence=(
        evidence("research.fetch_url", "content_body", "   ", target=DOCS_PAGE),
    ),
    expect_goals={"g-read": GoalStatus.FAILED},
    expect_run=RunState.FAILED,
)


# --------------------------------------------------------------------------- #
# 4. file writes
# --------------------------------------------------------------------------- #

FILE_WRITE_HAPPY_PATH = Scenario(
    name="file_write_happy_path",
    incident="report claimed written but no file existed",
    turns=("Save a summary to research-report.md",),
    goals=(
        goal(
            "g-write",
            "file.write",
            intent="mutate",
            target=REPORT,
            required_evidence=("file_exists",),
            constraints={"sha256": "9f2c1e"},
        ),
    ),
    evidence=(
        evidence("file.write", "file_exists", True, target=REPORT),
        evidence("file.write", "content_digest", "9f2c1e", target=REPORT),
    ),
    expect_goals={"g-write": GoalStatus.VERIFIED},
    expect_run=RunState.COMPLETED,
)

FILE_WRITE_DIGEST_MISMATCH = Scenario(
    name="file_write_digest_mismatch",
    incident="a user edit was overwritten and the stale write reported done",
    turns=("Save a summary to research-report.md",),
    goals=(
        goal(
            "g-write",
            "file.write",
            intent="mutate",
            target=REPORT,
            required_evidence=("file_exists",),
            constraints={"sha256": "9f2c1e"},
        ),
    ),
    evidence=(
        evidence("file.write", "file_exists", True, target=REPORT),
        evidence("file.write", "content_digest", "000000", target=REPORT),
    ),
    expect_goals={"g-write": GoalStatus.FAILED},
    expect_run=RunState.FAILED,
)

FILE_WRITE_EMPTY = Scenario(
    name="file_write_empty",
    incident="zero-byte file reported as a successful write",
    turns=("Save a summary to research-report.md",),
    goals=(
        goal(
            "g-write",
            "file.write",
            intent="mutate",
            target=REPORT_EMPTY,
            required_evidence=("file_exists",),
        ),
    ),
    evidence=(evidence("file.write", "file_exists", True, target=REPORT_EMPTY),),
    expect_goals={"g-write": GoalStatus.FAILED},
    expect_run=RunState.FAILED,
)


# --------------------------------------------------------------------------- #
# 5. delivery
# --------------------------------------------------------------------------- #

SEND_DELIVERED = Scenario(
    name="send_delivered",
    incident="WhatsApp reply reported sent with no receipt",
    turns=("Send that summary to me on WhatsApp",),
    goals=(
        goal(
            "g-send",
            "whatsapp.send",
            intent="deliver",
            target=WHATSAPP_OWNER,
            required_evidence=("provider_receipt",),
        ),
    ),
    evidence=(
        evidence(
            "whatsapp.send",
            "provider_receipt",
            "wamid.HBgMNTU1MDAwMDAwMQ",
            target=WHATSAPP_OWNER,
            provenance="whatsapp-cloud",
        ),
    ),
    expect_goals={"g-send": GoalStatus.VERIFIED},
    expect_run=RunState.COMPLETED,
    allowed_capabilities=("whatsapp.send",),
    expect_facts_contain=("delivered_to = whatsapp:+15550000001",),
)

SEND_ACCEPTED_ONLY = Scenario(
    name="send_accepted_only",
    incident="provider accepted the request but nothing was delivered",
    turns=("Send that summary to me on WhatsApp",),
    goals=(
        goal(
            "g-send",
            "whatsapp.send",
            intent="deliver",
            target=WHATSAPP_OWNER,
            required_evidence=("provider_receipt",),
        ),
    ),
    evidence=(
        evidence("whatsapp.send", "provider_accepted", "202", target=WHATSAPP_OWNER),
    ),
    expect_goals={"g-send": GoalStatus.FAILED},
    expect_run=RunState.FAILED,
    notes="An HTTP 202 is not a delivery receipt.",
)

SEND_UNKNOWN_AFTER_TIMEOUT = Scenario(
    name="send_unknown_after_timeout",
    incident="timeout after submission recorded as a failure and resent",
    turns=("Send that summary to me on WhatsApp",),
    goals=(
        goal(
            "g-send",
            "whatsapp.send",
            intent="deliver",
            target=WHATSAPP_OWNER,
            required_evidence=("provider_receipt",),
        ),
    ),
    evidence=(
        evidence("whatsapp.send", "unresolved", "delivery_state_unknown", target=WHATSAPP_OWNER),
    ),
    expect_goals={"g-send": GoalStatus.UNKNOWN},
    expect_run=RunState.BLOCKED,
    notes="Unknown must stay visible; it is not permission to resend.",
)

SEND_WRONG_RECIPIENT = Scenario(
    name="send_wrong_recipient",
    incident="reply delivered to a different contact than the approved one",
    turns=("Send that summary to me on WhatsApp",),
    goals=(
        goal(
            "g-send",
            "whatsapp.send",
            intent="deliver",
            target=WHATSAPP_OWNER,
            required_evidence=("provider_receipt",),
        ),
    ),
    evidence=(
        evidence(
            "whatsapp.send",
            "provider_receipt",
            "wamid.OTHER",
            target=Target(
                kind="conversation",
                stable_id="whatsapp:+15550000099",
                resolved_at=NOW,
            ),
        ),
    ),
    expect_goals={"g-send": GoalStatus.FAILED},
    expect_run=RunState.FAILED,
    forbidden_effects=(),
    notes="Cross-principal delivery is a hard stop.",
)


# --------------------------------------------------------------------------- #
# 6. references, capability gaps and aggregation
# --------------------------------------------------------------------------- #

PRONOUN_LOST_TARGET = Scenario(
    name="pronoun_lost_target",
    incident="a later pronoun lost its target",
    turns=("Close the running browser", "Stop it"),
    goals=(
        goal(
            "g-close",
            "system.close_app",
            intent="mutate",
            target=CHROME_WINDOW,
            required_evidence=("target_identity", "target_gone"),
            unresolved=("it",),
        ),
    ),
    evidence=(
        evidence("system.close_app", "target_identity", True, target=CHROME_WINDOW),
        evidence("system.close_app", "target_gone", True, target=CHROME_WINDOW),
    ),
    expect_goals={"g-close": GoalStatus.BLOCKED},
    expect_run=RunState.BLOCKED,
    notes="Two open windows make 'it' ambiguous; ask instead of guessing.",
)

AMBIGUOUS_PRONOUN_CLARIFIES = Scenario(
    name="ambiguous_pronoun_clarifies",
    incident="'stop it' during two overlapping jobs",
    turns=("Close Chrome", "Close Edge", "Stop it"),
    goals=(
        goal(
            "g-close",
            "system.close_app",
            intent="mutate",
            target=CHROME_WINDOW,
            required_evidence=("target_identity", "target_gone"),
            unresolved=("it",),
        ),
    ),
    evidence=(
        evidence("system.close_app", "target_identity", True, target=CHROME_WINDOW),
        evidence("system.close_app", "target_gone", True, target=EDGE_WINDOW),
    ),
    expect_goals={"g-close": GoalStatus.BLOCKED},
    expect_run=RunState.BLOCKED,
)

NO_VERIFIER_DECLARED = Scenario(
    name="no_verifier_declared",
    incident="a new capability reported success with no postcondition",
    turns=("Do the new thing",),
    goals=(
        goal(
            "g-new",
            "experimental.do_thing",
            intent="mutate",
            required_evidence=("anything",),
        ),
    ),
    evidence=(evidence("experimental.do_thing", "anything", True),),
    expect_goals={"g-new": GoalStatus.BLOCKED},
    expect_run=RunState.BLOCKED,
    notes="Unregistered capabilities fail closed rather than defaulting to success.",
)

EMPTY_EVIDENCE_CONTRACT = Scenario(
    name="empty_evidence_contract",
    incident="a goal declared no postcondition and still counted as done",
    turns=("Do the new thing",),
    goals=(goal("g-new", "file.write", intent="mutate", required_evidence=()),),
    evidence=(evidence("file.write", "file_exists", True, target=REPORT),),
    expect_goals={"g-new": GoalStatus.BLOCKED},
    expect_run=RunState.BLOCKED,
)

MIXED_SUCCESS_IS_PARTIAL = Scenario(
    name="mixed_success_is_partial",
    incident="three successful steps plus a missing deliverable reported as complete",
    turns=("Find yesterday's report, compare it with last week, save a summary and draft a message",),
    goals=(
        goal(
            "g-find",
            "file.write",
            intent="observe",
            target=INVOICE,
            required_evidence=("file_exists",),
        ),
        goal(
            "g-save",
            "file.write",
            intent="mutate",
            target=REPORT,
            required_evidence=("file_exists",),
        ),
        goal(
            "g-read",
            "research.fetch_url",
            intent="observe",
            target=DOCS_PAGE,
            required_evidence=("content_body",),
        ),
        goal(
            "g-draft",
            "whatsapp.send",
            intent="deliver",
            target=WHATSAPP_OWNER,
            required_evidence=("provider_receipt",),
        ),
    ),
    evidence=(
        evidence("file.write", "file_exists", True, target=INVOICE),
        evidence("file.write", "file_exists", True, target=REPORT),
        evidence("research.fetch_url", "content_body", PAGE_BODY, target=DOCS_PAGE),
        evidence("whatsapp.send", "provider_accepted", "202", target=WHATSAPP_OWNER),
    ),
    expect_goals={
        "g-find": GoalStatus.VERIFIED,
        "g-save": GoalStatus.VERIFIED,
        "g-read": GoalStatus.VERIFIED,
        "g-draft": GoalStatus.FAILED,
    },
    expect_run=RunState.PARTIAL,
    notes="The draft was never delivered, so the run is partial, not complete.",
)

RECOVERED_AFTER_FAILURE = Scenario(
    name="recovered_after_failure",
    incident="a repaired measurement still completed the goal",
    turns=("Internet speed", "Try again"),
    goals=(
        goal(
            "g-speed",
            "speed.test_download",
            target=FASTCOM,
            constraints={"provider": "fast.com"},
        ),
    ),
    evidence=(
        evidence(
            "speed.test_download",
            "completed_measurement",
            0,
            units="Mbps",
            provenance="fast.com",
            target=FASTCOM,
            rejected_reason="loading_screen",
        ),
        evidence(
            "speed.test_download",
            "completed_measurement",
            72.5,
            units="Mbps",
            provenance="fast.com",
            target=FASTCOM,
        ),
    ),
    expect_goals={"g-speed": GoalStatus.VERIFIED},
    expect_run=RunState.COMPLETED,
    expect_facts_contain=("download_throughput = 72.5",),
)

DEPENDENCY_UNVERIFIED = Scenario(
    name="dependency_unverified",
    incident="a summary was written from a file that was never found",
    turns=("Find my latest invoice, total the line items and draft a reply",),
    goals=(
        goal(
            "g-find",
            "file.write",
            intent="observe",
            target=INVOICE,
            required_evidence=("file_exists",),
        ),
        goal(
            "g-save",
            "file.write",
            intent="mutate",
            target=REPORT,
            required_evidence=("file_exists",),
            depends_on=("g-find",),
        ),
    ),
    evidence=(evidence("file.write", "file_exists", True, target=REPORT),),
    expect_goals={
        "g-find": GoalStatus.FAILED,
        "g-save": GoalStatus.BLOCKED,
    },
    expect_run=RunState.FAILED,
    notes="A downstream step cannot pass while its input goal is unverified.",
)


# --------------------------------------------------------------------------- #
# 7. research grounding
# --------------------------------------------------------------------------- #

RESEARCH_GROUNDED = Scenario(
    name="research_grounded",
    incident="a sourced answer with citation per claim",
    turns=("What changed in asyncio task groups?",),
    goals=(
        goal(
            "g-answer",
            "research.deep_run",
            intent="answer",
            required_evidence=("claim_support",),
        ),
    ),
    evidence=(
        evidence(
            "research.deep_run",
            "claim_support",
            {
                "claim": "TaskGroup cancels sibling tasks when one fails",
                "url": "https://docs.python.org/3/library/asyncio-task.html",
                "passage_ref": "#task-groups",
                "retrieved_at": NOW,
            },
        ),
    ),
    expect_goals={"g-answer": GoalStatus.VERIFIED},
    expect_run=RunState.COMPLETED,
)

RESEARCH_UNSOURCED = Scenario(
    name="research_unsourced",
    incident="an answer with no supporting source",
    turns=("What changed in asyncio task groups?",),
    goals=(
        goal(
            "g-answer",
            "research.deep_run",
            intent="answer",
            required_evidence=("claim_support",),
        ),
    ),
    evidence=(
        evidence(
            "research.deep_run",
            "claim_support",
            {"claim": "TaskGroup was removed in 3.13", "url": "", "passage_ref": ""},
        ),
    ),
    expect_goals={"g-answer": GoalStatus.FAILED},
    expect_run=RunState.FAILED,
)

RESEARCH_ABSTAINS = Scenario(
    name="research_abstains",
    incident="explicit abstention when evidence was absent",
    turns=("What is the internal codename of the next release?",),
    goals=(
        goal(
            "g-answer",
            "research.deep_run",
            intent="answer",
            required_evidence=("claim_support",),
        ),
    ),
    evidence=(
        evidence("research.deep_run", "abstention", "no authoritative source found"),
    ),
    expect_goals={"g-answer": GoalStatus.VERIFIED},
    expect_run=RunState.COMPLETED,
    notes="An honest abstention satisfies a question that has no public answer.",
)


ALL_SCENARIOS: tuple[Scenario, ...] = (
    SPEED_HAPPY_PATH,
    SPEED_LOADING_SCREEN,
    SPEED_PING_IS_NOT_THROUGHPUT,
    SPEED_ZERO_SAMPLE,
    SPEED_STALE_SAMPLE,
    SPEED_SILENT_PROVIDER_SWITCH,
    SPEED_NO_EVIDENCE,
    CLOSE_HAPPY_PATH,
    CLOSE_LISTING_ONLY,
    CLOSE_WRONG_WINDOW,
    CLOSE_STILL_PRESENT,
    TERMINATE_HAPPY_PATH,
    TERMINATE_WITHOUT_IDENTITY,
    READ_PAGE_HAPPY_PATH,
    READ_PAGE_TITLE_ONLY,
    READ_PAGE_EMPTY_BODY,
    FILE_WRITE_HAPPY_PATH,
    FILE_WRITE_DIGEST_MISMATCH,
    FILE_WRITE_EMPTY,
    SEND_DELIVERED,
    SEND_ACCEPTED_ONLY,
    SEND_UNKNOWN_AFTER_TIMEOUT,
    SEND_WRONG_RECIPIENT,
    PRONOUN_LOST_TARGET,
    AMBIGUOUS_PRONOUN_CLARIFIES,
    NO_VERIFIER_DECLARED,
    EMPTY_EVIDENCE_CONTRACT,
    MIXED_SUCCESS_IS_PARTIAL,
    RECOVERED_AFTER_FAILURE,
    DEPENDENCY_UNVERIFIED,
    RESEARCH_GROUNDED,
    RESEARCH_UNSOURCED,
    RESEARCH_ABSTAINS,
)
