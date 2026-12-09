from types import SimpleNamespace

import pytest

from whisper_input import transcribe_dictation


def segment(text, score, count=4):
    return SimpleNamespace(text=text, avg_logprob=score, tokens=list(range(count)))


class RecordedDecodes:
    supported_languages = ["de", "en", "fr"]

    def __init__(self, *, probabilities=None, seconds=30, first=None, second=None):
        self.probabilities = ([("de", 0.55), ("en", 0.32), ("fr", 0.13)]
                              if probabilities is None else probabilities)
        self.seconds = seconds
        self.first = [segment("eins", -1.1)] if first is None else first
        self.second = [segment("one", -0.6)] if second is None else second
        self.options = []

    def transcribe(self, audio, **options):
        self.options.append(options)
        language, prob = self.probabilities[0]
        explicit = options["language"]
        info = SimpleNamespace(language=explicit or language, language_probability=1 if explicit else prob,
                               all_language_probs=None if explicit else self.probabilities, duration=self.seconds)
        return iter(self.second if len(self.options) > 1 else self.first), info


def run(model, header="en-PH", language=None, multilingual=False):
    segments, info = transcribe_dictation(
        model, object(), language=language, accept_language=header,
        beam_size=5, vad_filter=True, multilingual=multilingual,
    )
    return "".join(s.text for s in segments), info.language


def test_uncertain_runner_up_can_win_with_stronger_token_weighted_evidence():
    model = RecordedDecodes(second=[segment("one", -0.5, 12), segment(" two", -1.7, 1)])
    assert run(model, "fr;q=0.2, en-PH;q=0.9") == ("one two", "en")
    assert [o["language"] for o in model.options] == [None, "en"]
    assert all(o["beam_size"] == 5 and o["vad_filter"] and not o["multilingual"] for o in model.options)


@pytest.mark.parametrize("second", [
    [segment("one", -0.99)],  # improvement smaller than 0.15
    [segment("one", -1.3, 12), segment("two", -0.1, 1)],  # long weak segment
    [segment("  ", -0.01)], [], [segment("one", -0.1, 0)],
])
def test_retry_without_material_evidence_keeps_native_result(second):
    model = RecordedDecodes(second=second)
    assert run(model) == ("eins", "de")
    assert len(model.options) == 2


@pytest.mark.parametrize(("settings", "args"), [
    ({}, {"language": "de-CH"}), ({}, {"multilingual": True}),
    ({}, {"header": ""}), ({}, {"header": None}), ({}, {"header": "en;q=0"}),
    ({}, {"header": "fr, en;q=0.9"}), ({}, {"header": "fr, en"}),
    ({}, {"header": "*, en;q=0.9"}), ({}, {"header": "xx-ZZ, en;q=0.9"}),
    ({"seconds": 30.01}, {}),
    ({"probabilities": [("de", .65), ("en", .35)]}, {}),
    ({"probabilities": [("de", .4), ("en", .24), ("fr", .23)]}, {}),
    ({"probabilities": [("de", .58), ("en", .27), ("fr", .15)]}, {}),
    ({"probabilities": [("de", .39), ("fr", .32), ("en", .29)]}, {}),
])
def test_other_languages_settings_and_long_or_confident_audio_decode_once(settings, args):
    model = RecordedDecodes(**settings)
    assert run(model, **args) == ("eins", "de")
    assert len(model.options) == 1


def test_silence_in_the_first_decode_cannot_be_reinterpreted_as_words():
    model = RecordedDecodes(first=[])
    assert run(model) == ("", "de")
    assert len(model.options) == 1


def test_optional_decode_error_still_returns_completed_automatic_dictation():
    def interrupted():
        yield segment("unfinished", -0.4)
        raise RuntimeError("Interrupted during decoding")

    model = RecordedDecodes(second=interrupted())
    assert run(model) == ("eins", "de")
    assert len(model.options) == 2
