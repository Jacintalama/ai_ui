"""The builder is told what an AIUI step hands the next step (2026-12-01).

Standup 2026-12-01: a workflow built from the chat read Gmail through an AIUI
step, ran, and "gives me a wrong output, I think I need to fix the
JavaScript". The step answers with ONE n8n item holding the tool's whole
answer ({email_count, emails: [...]}, measured on the live service), and
nothing told the model, so a Code node written as one item per email reads
nothing. The catalogue the model builds from now says the shape.
"""
import n8n_nodes


def test_the_aiui_step_says_it_is_one_item_with_the_whole_answer():
    s = n8n_nodes.NODES["aiuiTool"].summary
    assert "ONE item" in s
    for word in ("items", "item", "emails", "events", "count"):
        assert word in s, word
    assert "$input.first().json" in s


def test_the_code_node_says_how_to_read_an_aiui_step():
    s = n8n_nodes.NODES["code"].summary
    assert "$input.first().json" in s
    assert "aiuiTool" in s


def test_the_model_sees_it_in_the_catalogue():
    text = n8n_nodes.describe()
    assert "never one item per record" in text
