/** Streaming state is independent of form edits so arriving status never loses draft changes. */
export interface Participant {
  model_id: string;
  label: string;
  style: string;
  custom_prompt: string;
  conviction: string;
  side: string;
  system_prompt_override: string;
  dialogue_only: boolean;
  no_thoughts_as_actions: boolean;
  no_self_narration: boolean;
  temperature: number;
  top_p: number;
  max_tokens: number;
  seed: number | null;
  thinking_mode: string;
  reasoning_effort: string | null;
}
export interface Narrator
  extends Omit<
    Participant,
    | "style"
    | "custom_prompt"
    | "conviction"
    | "side"
    | "system_prompt_override"
    | "dialogue_only"
    | "no_thoughts_as_actions"
    | "no_self_narration"
  > {
  system_prompt: string;
}
export interface Draft {
  title: string;
  scene_prompt: string;
  first_speaker: string;
  turn_limit: number | null;
  time_limit_seconds: number | null;
  auto_compact_threshold: number;
  keep_recent_turns: number;
  show_thinking: boolean;
  model_a_config: Participant;
  model_b_config: Participant;
  narrator_enabled: boolean;
  narrator_config: Narrator;
  narrator_cadence_mode: string;
  narrator_cadence_n: number;
}
export interface Debate extends Draft {
  id: string;
  status: string;
  message_count: number;
  elapsed_active_seconds: number;
  last_error: string | null;
  model_a_ctx_loaded: number | null;
  model_b_ctx_loaded: number | null;
  narrator_ctx_loaded: number | null;
}
export interface Message {
  id: string;
  sender: string;
  turn_index: number;
  content: string;
  thinking: string;
  model_id: string;
  completion_tokens: number | null;
  prompt_tokens: number | null;
  tokens_per_sec: number | null;
  duration_ms: number | null;
  loaded_context_tokens: number | null;
  answered_node: string | null;
}
export interface Turn {
  content: string;
  thinking: string;
  speaker: string;
  model_id: string;
  turn_index: number;
  status_hint?: string;
}
export interface Compaction {
  id: string;
  through_message_id: string;
  summary_text: string;
  trigger_reason: string;
}
export interface Detail {
  debate: Debate | null;
  messages: Message[];
  compactions: Compaction[];
  active_turn: Turn | null;
  global_active_debate_id: string | null;
  error: string | null;
}
export interface Model {
  id: string;
  supports_streaming: boolean;
  is_adaptor: boolean;
  loaded_context: number | null;
  context_guaranteed: number | null;
  context_max: number | null;
  node_may_wake: boolean;
  reasoning_effort_levels: string[];
}
export const initialState: Detail = {
  debate: null,
  messages: [],
  compactions: [],
  active_turn: null,
  global_active_debate_id: null,
  error: null,
};
export const participant = (): Participant => ({
  model_id: "",
  label: "",
  style: "adversarial",
  custom_prompt: "",
  conviction: "firm",
  side: "",
  system_prompt_override: "",
  dialogue_only: false,
  no_thoughts_as_actions: false,
  no_self_narration: false,
  temperature: 0.7,
  top_p: 0.95,
  max_tokens: 2048,
  seed: null,
  thinking_mode: "default",
  reasoning_effort: null,
});
export const freshDraft = (): Draft => ({
  title: "Untitled Debate",
  scene_prompt: "",
  first_speaker: "A",
  turn_limit: 10,
  time_limit_seconds: null,
  auto_compact_threshold: 0.78,
  keep_recent_turns: 4,
  show_thinking: true,
  model_a_config: participant(),
  model_b_config: participant(),
  narrator_enabled: false,
  narrator_config: {
    model_id: "",
    label: "Narrator",
    system_prompt: "",
    temperature: 0.7,
    top_p: 0.95,
    max_tokens: 1024,
    seed: null,
    thinking_mode: "default",
    reasoning_effort: null,
  },
  narrator_cadence_mode: "every_turn",
  narrator_cadence_n: 1,
});
function upsert<T extends { id: string }>(items: T[], item: T): T[] {
  return items.some((x) => x.id === item.id)
    ? items.map((x) => (x.id === item.id ? item : x))
    : [...items, item];
}
// Payloads are discriminated by the SSE event name; a completed DTO replaces only its buffer.
export function applyEvent(
  state: Detail,
  name: string,
  payload: unknown,
): Detail {
  const data = payload as {
    debate?: Debate;
    active_turn?: Turn | null;
    message?: Message;
    compaction?: Compaction;
    text?: string;
    global_active_debate_id?: string | null;
    message_text?: string;
  };
  switch (name) {
    case "snapshot":
      return {
        ...state,
        debate: data.debate ?? state.debate,
        active_turn: data.active_turn ?? null,
        global_active_debate_id: data.global_active_debate_id ?? null,
      };
    case "status":
      return {
        ...state,
        debate: data.debate ?? state.debate,
        active_turn:
          data.debate?.status === "running" ? state.active_turn : null,
      };
    case "turn_start":
      return { ...state, active_turn: payload as Turn, error: null };
    case "thinking_delta":
      return state.active_turn
        ? {
            ...state,
            active_turn: {
              ...state.active_turn,
              thinking: state.active_turn.thinking + (data.text ?? ""),
            },
          }
        : state;
    case "content_delta":
      return state.active_turn
        ? {
            ...state,
            active_turn: {
              ...state.active_turn,
              content: state.active_turn.content + (data.text ?? ""),
            },
          }
        : state;
    case "turn_complete":
      return {
        ...state,
        messages: data.message
          ? upsert(state.messages, data.message)
          : state.messages,
        debate: data.debate ?? state.debate,
        active_turn: null,
      };
    case "message":
      return {
        ...state,
        messages: data.message
          ? upsert(state.messages, data.message)
          : state.messages,
      };
    case "compaction":
      return {
        ...state,
        compactions: data.compaction
          ? upsert(state.compactions, data.compaction)
          : state.compactions,
      };
    case "error":
      return {
        ...state,
        error:
          (payload as { message?: string }).message ??
          "The debate paused. Try resuming it.",
      };
    default:
      return state;
  }
}
