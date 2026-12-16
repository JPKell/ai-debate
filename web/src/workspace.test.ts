import { describe, expect, it } from "vitest";
import { applyEvent, initialState } from "./workspace";

describe("stream reconnection", () => {
  it("replaces the active buffer on snapshots and deduplicates completed messages", () => {
    let s = initialState;
    s = applyEvent(s, "snapshot", {
      debate: { id: "one" },
      active_turn: { content: "part", thinking: "private" },
    });
    s = applyEvent(s, "content_delta", { text: " two" });
    expect(s.active_turn?.content).toBe("part two");
    s = applyEvent(s, "thinking_delta", { text: " reasoning" });
    expect(s.active_turn?.thinking).toBe("private reasoning");
    const message = { id: "message-one", content: "part two" };
    s = applyEvent(s, "turn_complete", { message, debate: { id: "one" } });
    s = applyEvent(s, "message", { message });
    expect(s.messages).toHaveLength(1);
    expect(s.active_turn).toBeNull();
  });
  it("keeps compactions on their original messages and reports errors", () => {
    let s = applyEvent(initialState, "compaction", {
      compaction: { id: "c", through_message_id: "m" },
    });
    s = applyEvent(s, "compaction", {
      compaction: { id: "c", through_message_id: "m" },
    });
    expect(s.compactions).toHaveLength(1);
    s = applyEvent(s, "error", { message: "Compute is asleep" });
    expect(s.error).toBe("Compute is asleep");
  });
});
