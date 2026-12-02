"""Every run records how many rounds it took (2026-12-02).

A round is one completion that answered. Each resends the brief and every
earlier result, so rounds are what made a cron run with tools cost 20k
prompt tokens against 3.8k without. The brief now asks for independent
tools in one step (test_agent_brief); this column is how we see whether
models do it.
"""
import inspect
import pathlib

import agent_activity
import agent_escalation


def test_each_completion_that_answered_is_a_round():
    u = agent_escalation.TurnUsage()
    assert u.rounds == 0
    u.add("z-ai/glm-4.5-air:free", {"prompt_tokens": 4000,
                                    "completion_tokens": 50})
    u.add("z-ai/glm-4.5-air:free", None)
    assert u.rounds == 2


def test_the_run_row_gets_its_rounds():
    src = " ".join(inspect.getsource(agent_activity.finish_run).split())
    assert "rounds = :rounds" in src
    assert '"rounds": usage.rounds' in src


def test_the_migration_adds_the_column_and_can_be_undone():
    here = pathlib.Path(agent_activity.__file__).parent / "migrations"
    up = (here / "078_agent_run_rounds.sql").read_text(encoding="utf-8")
    down = (here / "rollbacks" / "078_agent_run_rounds.down.sql").read_text(
        encoding="utf-8")
    assert "ADD COLUMN IF NOT EXISTS rounds INTEGER" in up
    assert "DROP COLUMN IF EXISTS rounds" in down
