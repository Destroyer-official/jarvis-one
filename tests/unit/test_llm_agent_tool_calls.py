from __future__ import annotations

from jarvis_one.agents.llm_agent import Function, FunctionCall, LLMAgent


def test_xml_tool_call_is_parsed_and_removed_from_user_content():
    agent = LLMAgent.__new__(LLMAgent)
    functions = [Function("system.file_read", "Read a file", {"path": "string"})]
    response = (
        'Reading the file now.\n<function name="system.file_read">'
        '{"path":"D:\\\\audit\\\\gateway.log"}'
        "</function>"
    )

    call = agent._parse_function_call(response, functions)

    assert call == FunctionCall(
        name="system.file_read",
        arguments={"path": "D:\\audit\\gateway.log"},
    )
    assert agent._clean_function_call_from_content(response) == "Reading the file now."


def test_xml_tool_call_rejects_unavailable_tools():
    agent = LLMAgent.__new__(LLMAgent)

    call = agent._parse_function_call(
        '<function name="system.shell">{"command":"whoami"}</function>',
        [],
    )

    assert call is None
