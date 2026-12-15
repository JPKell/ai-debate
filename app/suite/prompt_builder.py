"""
Purpose: Compose debate/roleplay system prompts (including dialogue constraints and 3rd Action Narrator) and build role-flipped chat histories.
Role: util
Patterns: none
Depends on: app.schemas
Exposes: STYLE_PRESETS, CONVICTION_LEVELS, compose_system_prompt, compose_narrator_system_prompt, build_messages_for_narrator, build_messages_for_speaker
Tests: tests/test_prompt_builder.py
Invariants: Never includes any model's private thinking text in the conversation history sent to any model (A, B, or Narrator).
"""

from __future__ import annotations

import json

from suite_common.prompts import load

from app.schemas import CompactionRecord, DebateRecord, MessageRecord, ModelParticipantConfig, TurnSpeaker


def _text(name):
    return json.loads(load(name).template)


def _render(name, *values):
    return _text(name).format(*values)


STYLE_PRESETS: dict[str, dict[str, str]] = {
    "adversarial": {
        "name": "Adversarial",
        "description": _text("debate-bae3fa4af536"),
        "instruction": _text("debate-a541f12e86a9"),
    },
    "cooperative": {
        "name": "Cooperative",
        "description": _text("debate-0f011349d823"),
        "instruction": _text("debate-385ce6a2f98d"),
    },
    "explorative": {
        "name": "Explorative",
        "description": _text("debate-be00f9abb6ec"),
        "instruction": _text("debate-06f0391280ac"),
    },
    "custom": {"name": "Custom", "description": "Use your own custom style instructions.", "instruction": ""},
}
CONVICTION_LEVELS: dict[str, dict[str, str]] = {
    "immovable": {
        "name": "Immovable",
        "description": "Never change position; treat your stance as non-negotiable.",
        "instruction": _text("debate-211c3a9d7dc9"),
    },
    "firm": {
        "name": "Firm",
        "description": "High evidence bar; hold ground unless given decisive proof.",
        "instruction": _text("debate-04395147aaf9"),
    },
    "balanced": {
        "name": "Balanced",
        "description": "Open to strong arguments while steadily advocating your side.",
        "instruction": _text("debate-97e5ee9fab3b"),
    },
    "flexible": {
        "name": "Flexible",
        "description": "Willing to shift perspective if persuaded by better reasoning.",
        "instruction": _text("debate-439e2eccc45b"),
    },
    "synthesis": {
        "name": "Synthesis-seeking",
        "description": _text("debate-36b1db11aeaa"),
        "instruction": _text("debate-eafb65020d9a"),
    },
}


def compose_system_prompt(
    *,
    participant: ModelParticipantConfig,
    opponent_label: str,
    scene_prompt: str,
    narrator_enabled: bool = False,
    narrator_label: str = "Narrator",
) -> str:
    """Compose the full system prompt for one debating model.

    Parameters:
        participant: Configuration for the speaking participant.
        opponent_label: Display label of the opposing participant.
        scene_prompt: Shared topic / framing for the debate.
        narrator_enabled: Whether the 3rd Action Narrator model is active in this debate.
        narrator_label: Display label used to prefix Action Narrator messages in history.
    Returns:
        System prompt string ready for the LLM `system` message.
    Side effects:
        None.
    """
    effective_narrator = narrator_label.strip() or "Narrator"
    rules: list[str] = []
    if participant.dialogue_only:
        rules.append(_render("debate-fd0feb3e0db5", opponent_label))
    if participant.no_thoughts_as_actions:
        rules.append(_text("debate-3557623017b7"))
    if participant.no_self_narration or narrator_enabled:
        if narrator_enabled:
            rules.append(_render("debate-7e9dde65f94b", effective_narrator, opponent_label))
        else:
            rules.append(_text("debate-e55a2b39aaca"))
    if narrator_enabled:
        rules.append(_render("debate-342100c9394a", effective_narrator, effective_narrator, opponent_label))
    if participant.system_prompt_override.strip():
        base = participant.system_prompt_override.strip()
        if rules:
            base = f"{base}\n\nInteraction Rules:\n" + "\n".join(rules)
        if scene_prompt.strip() and scene_prompt.strip() not in base:
            return f"{base}\n\nDebate Scene / Topic:\n{scene_prompt.strip()}"
        return base
    my_label = participant.effective_label("Debater")
    style_text = (
        participant.custom_prompt.strip()
        if participant.style == "custom"
        else STYLE_PRESETS.get(participant.style, STYLE_PRESETS["adversarial"])["instruction"]
    )
    conviction_text = CONVICTION_LEVELS.get(participant.conviction, CONVICTION_LEVELS["firm"])["instruction"]
    opening_line = (
        f"You are '{my_label}', speaking directly to '{opponent_label}' in a live back-and-forth exchange."
        if participant.dialogue_only
        else f"You are '{my_label}', participating in a live back-and-forth debate against '{opponent_label}'."
    )
    guidance_line = (
        _render("debate-ac4cc2c5a39c", opponent_label, effective_narrator)
        if narrator_enabled
        else _text("debate-034790a5d4d6")
    )
    parts: list[str] = [opening_line, guidance_line]
    if style_text:
        parts.append(f"Debate Style:\n{style_text}")
    parts.append(conviction_text)
    if participant.side.strip():
        parts.append(f"Your Assigned Side / Position:\n{participant.side.strip()}")
    if rules:
        parts.append("Interaction Rules:\n" + "\n".join(rules))
    if scene_prompt.strip():
        parts.append(f"Debate Scene / Topic:\n{scene_prompt.strip()}")
    return "\n\n".join(parts)


def compose_narrator_system_prompt(debate: DebateRecord) -> str:
    """Compose the system prompt for the 3rd Action Narrator model.

    Parameters:
        debate: DebateRecord containing participant labels, narrator config, and scene prompt.
    Returns:
        System prompt string guiding the Action Narrator.
    Side effects:
        None.
    """
    label_a = debate.model_a_config.effective_label("Model A")
    label_b = debate.model_b_config.effective_label("Model B")
    narrator_label = debate.narrator_config.effective_label("Narrator")
    custom = debate.narrator_config.system_prompt.strip()
    if custom:
        parts = [custom]
    else:
        parts = [
            _render("debate-9926600a2980", narrator_label, label_a, label_b),
            _text("debate-8450db4af7f4"),
            _render("debate-cd5b36f239b0", label_a, label_b),
        ]
    if debate.scene_prompt.strip():
        parts.append(f"Scene / Setting:\n{debate.scene_prompt.strip()}")
    return "\n\n".join(parts)


def build_messages_for_narrator(
    *, debate: DebateRecord, history: list[MessageRecord], latest_compaction: CompactionRecord | None = None
) -> list[dict[str, str]]:
    """Build OpenAI chat `messages` list for the 3rd Action Narrator model.

    Parameters:
        debate: Current DebateRecord.
        history: Ordered list of prior transcript messages.
        latest_compaction: Optional latest compaction summary.
    Returns:
        List of OpenAI-compatible message dicts excluding all private thinking text.
    Side effects:
        None.
    """
    label_a = debate.model_a_config.effective_label("Model A")
    label_b = debate.model_b_config.effective_label("Model B")
    system_prompt = compose_narrator_system_prompt(debate)
    effective_history = history
    if latest_compaction is not None:
        system_prompt = (
            f"{system_prompt}\n\nSummary of Earlier Scene Turns (compacted):\n{latest_compaction.summary_text.strip()}"
        )
        cut_idx = next((i for i, m in enumerate(history) if m.id == latest_compaction.through_message_id), None)
        if cut_idx is not None:
            effective_history = history[cut_idx + 1 :]
    messages: list[dict[str, str]] = [{"role": "system", "content": system_prompt}]
    for msg in effective_history:
        text = msg.content.strip()
        if not text:
            continue
        if msg.sender == "narrator":
            role = "assistant"
            content = text
        elif msg.sender == "A":
            role = "user"
            content = f"[{label_a}]: {text}"
        elif msg.sender == "B":
            role = "user"
            content = f"[{label_b}]: {text}"
        else:
            role = "user"
            content = f"[Moderator]: {text}"
        if len(messages) == 1 and role == "assistant":
            messages.append({"role": "user", "content": "Set the opening physical beat of the scene."})
        if messages[-1]["role"] == role and role in ("user", "assistant"):
            messages[-1]["content"] = f"{messages[-1]['content']}\n\n{content}"
        else:
            messages.append({"role": role, "content": content})
    if messages[-1]["role"] != "user":
        messages.append(
            {"role": "user", "content": "Narrate the observable physical actions and scene beat that follow."}
        )
    return messages


def build_messages_for_speaker(
    *,
    debate: DebateRecord,
    history: list[MessageRecord],
    speaker: TurnSpeaker,
    latest_compaction: CompactionRecord | None = None,
) -> list[dict[str, str]]:
    """Build OpenAI chat `messages` list for the upcoming speaker with strict role-flipping.

    Parameters:
        debate: Debate record containing participant configs, narrator config, and scene prompt.
        history: Ordered list of prior transcript messages.
        speaker: Which participant ('A', 'B', or 'narrator') is about to speak.
        latest_compaction: Optional latest compaction summary; when set, only messages after
            `through_message_id` are sent verbatim while earlier turns are represented by the summary.
    Returns:
        List of OpenAI-compatible message dicts (`role`, `content`), guaranteed to exclude thinking text.
    Side effects:
        None.
    """
    if speaker == "narrator":
        return build_messages_for_narrator(debate=debate, history=history, latest_compaction=latest_compaction)
    participant = debate.model_a_config if speaker == "A" else debate.model_b_config
    opponent = debate.model_b_config if speaker == "A" else debate.model_a_config
    my_label = participant.effective_label("Model A" if speaker == "A" else "Model B")
    opponent_label = opponent.effective_label("Model B" if speaker == "A" else "Model A")
    narrator_label = debate.narrator_config.effective_label("Narrator")
    system_prompt = compose_system_prompt(
        participant=participant,
        opponent_label=opponent_label,
        scene_prompt=debate.scene_prompt,
        narrator_enabled=debate.narrator_enabled,
        narrator_label=narrator_label,
    )
    effective_history = history
    if latest_compaction is not None:
        system_prompt = (
            f"{system_prompt}\n\nSummary of Earlier Debate Turns (compacted):\n{latest_compaction.summary_text.strip()}"
        )
        cut_idx = next((i for i, m in enumerate(history) if m.id == latest_compaction.through_message_id), None)
        if cut_idx is not None:
            effective_history = history[cut_idx + 1 :]
    messages: list[dict[str, str]] = [{"role": "system", "content": system_prompt}]
    if not effective_history:
        topic_hint = f" on the topic: {debate.scene_prompt.strip()}" if debate.scene_prompt.strip() else ""
        opening = (
            _text("debate-a81c4e9c6ff5")
            if latest_compaction is not None
            else _render("debate-067db47bb67b", opponent_label, topic_hint, opponent_label)
            if participant.dialogue_only
            else _render("debate-913399d71ec8", topic_hint)
        )
        messages.append({"role": "user", "content": opening})
        return messages
    has_narrator_context = debate.narrator_enabled or any(m.sender == "narrator" for m in effective_history)
    narrator_in_latest_user_turn = False
    for msg in effective_history:
        text = msg.content.strip()
        if not text:
            continue
        if msg.sender == speaker:
            role = "assistant"
            content = text
            narrator_in_latest_user_turn = False
        elif msg.sender == "moderator":
            role = "user"
            content = f"[Moderator]: {text}"
        elif msg.sender == "narrator":
            role = "user"
            content = f"[{narrator_label}]: {text}"
            narrator_in_latest_user_turn = True
        else:
            role = "user"
            content = f"[{opponent_label}]: {text}" if has_narrator_context else text
        if len(messages) == 1 and role == "assistant":
            topic_hint = f" on the topic: {debate.scene_prompt.strip()}" if debate.scene_prompt.strip() else ""
            messages.append(
                {
                    "role": "user",
                    "content": _render("debate-067db47bb67b", opponent_label, topic_hint, opponent_label)
                    if participant.dialogue_only
                    else _render("debate-913399d71ec8", topic_hint),
                }
            )
        if messages[-1]["role"] == role and role in ("user", "assistant"):
            messages[-1]["content"] = f"{messages[-1]['content']}\n\n{content}"
        else:
            messages.append({"role": role, "content": content})
    if messages[-1]["role"] != "user":
        messages.append({"role": "user", "content": "Please continue your argument and respond to the debate so far."})
    elif narrator_in_latest_user_turn:
        messages[-1]["content"] = _render(
            "debate-618fd061c7d2", messages[-1]["content"], my_label, opponent_label, narrator_label
        )
    return messages
