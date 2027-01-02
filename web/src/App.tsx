import { useSession } from "@jpkell/auth-client";
import { apiFetch, ApiError, request, type Page } from "./api";
import {
  Accordion,
  Alert,
  AppShell,
  Badge,
  Button,
  Card,
  Checkbox,
  ConfirmDialog,
  Drawer,
  EmptyState,
  Field,
  Input,
  Markdown,
  Modal,
  PageHeader,
  PromptBox,
  Select,
  Skeleton,
  TextArea,
  ThemePicker,
  useTheme,
  useToast,
} from "@jpkell/ui";
import {
  useInfiniteQuery,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { ModelPanel } from "./ModelPanel";
import {
  applyEvent,
  freshDraft,
  initialState,
  type Debate,
  type Detail,
  type Draft,
  type Message,
  type Model,
  type Narrator,
  type Participant,
} from "./workspace";

interface SavedPrompt {
  id: string;
  name: string;
  content: string;
  style_category: string;
}
interface Preferences {
  theme: string;
  mode: "system" | "light" | "dark";
  density: "compact" | "comfortable";
  show_thinking_default: boolean;
}

export function App() {
  const session = useSession();
  if (session.status === "loading") return <Skeleton lines={5} />;
  if (session.status !== "signed-in")
    return (
      <Alert title="Sign in to ai-debate">
        Sign in through your suite account to open your debates.
      </Alert>
    );
  return <Workspace />;
}

function Workspace() {
  const qc = useQueryClient(),
    toast = useToast(),
    theme = useTheme(),
    session = useSession();
  const [id, setId] = useState<string | null>(() =>
    new URLSearchParams(location.search).get("debate"),
  );
  const [draft, setDraft] = useState<Draft>(freshDraft);
  const [detail, setDetail] = useState<Detail>(initialState);
  const [modelDrawer, setModelDrawer] = useState<"A" | "B" | null>(null);
  const [busy, setBusy] = useState(false),
    [error, setError] = useState<string | null>(null);
  const [historyOpen, setHistoryOpen] = useState(false),
    [settingsOpen, setSettingsOpen] = useState(false),
    [adminOpen, setAdminOpen] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<string | null>(null),
    [exportOpen, setExportOpen] = useState(false);
  const [includeThinking, setIncludeThinking] = useState(true),
    [includeStats, setIncludeStats] = useState(true),
    [showThinking, setShowThinking] = useState(true);
  const [continueTurns, setContinueTurns] = useState("5"),
    [continueMinutes, setContinueMinutes] = useState("5");
  const [jump, setJump] = useState<string | null>(null),
    [previewDraft, setPreviewDraft] = useState(draft);
  const feed = useRef<HTMLDivElement>(null),
    pinned = useRef(true),
    sequence = useRef(0),
    generation = useRef(0);
  const initializedTheme = useRef(false);
  const [prefsReady, setPrefsReady] = useState(false);
  const selected = useRef(id);
  selected.current = id;
  const models = useQuery({
    queryKey: ["models"],
    queryFn: () => request("listModels"),
    retry: false,
  });
  const prompts = useQuery({
    queryKey: ["prompts"],
    queryFn: () => apiFetch<Page<SavedPrompt>>("/api/v1/prompts?limit=200"),
  });
  const prefs = useQuery({
    queryKey: ["preferences"],
    queryFn: () => apiFetch<Preferences>("/api/v1/preferences"),
  });
  const history = useInfiniteQuery({
    queryKey: ["debates"],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) =>
      apiFetch<Page<Debate>>(
        "/api/v1/debates?limit=50" +
          (pageParam ? "&cursor=" + encodeURIComponent(pageParam) : ""),
      ),
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
  const preview = useQuery({
    queryKey: ["preview", previewDraft],
    queryFn: () =>
      apiFetch<{ A: string; B: string; narrator: string }>("/api/v1/preview", {
        method: "POST",
        json: previewDraft,
      }),
    retry: false,
  });
  useEffect(() => {
    const timer = setTimeout(() => setPreviewDraft(draft), 350);
    return () => clearTimeout(timer);
  }, [draft]);
  useEffect(() => {
    if (prefs.data && !initializedTheme.current) {
      initializedTheme.current = true;
      theme.set({
        theme: prefs.data.theme as typeof theme.theme,
        mode: prefs.data.mode,
        density: prefs.data.density,
      });
      setShowThinking(prefs.data.show_thinking_default);
      setPrefsReady(true);
    }
  }, [prefs.data]);
  useEffect(() => {
    if (!prefsReady) return;
    apiFetch("/api/v1/preferences", {
      method: "PATCH",
      json: {
        theme: theme.theme,
        mode: theme.mode,
        density: theme.density,
        show_thinking_default: showThinking,
      },
    }).catch((e) => setError((e as Error).message));
  }, [theme.theme, theme.mode, theme.density, showThinking, prefsReady]);
  useEffect(() => {
    const onPop = () =>
      setId(new URLSearchParams(location.search).get("debate"));
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, []);
  function select(id: string | null) {
    generation.current++;
    setId(id);
    setError(null);
    setJump(null);
    setHistoryOpen(false);
    historyUrl(id);
    if (!id) {
      setDraft({
        ...freshDraft(),
        show_thinking: prefs.data?.show_thinking_default ?? true,
      });
      setShowThinking(prefs.data?.show_thinking_default ?? true);
      setDetail(initialState);
    }
  }
  useEffect(() => {
    if (!id) return;
    const current = ++generation.current;
    let live = true;
    let stream: EventSource | undefined;
    setBusy(true);
    setDetail(initialState);
    apiFetch<Detail>(`/api/v1/debates/${id}`)
      .then((data) => {
        if (!live || current !== generation.current) return;
        setDraft(data.debate!);
        setShowThinking(data.debate!.show_thinking);
        setDetail({ ...data, error: null });
        stream = new EventSource(`/api/v1/debates/${id}/stream`);
        const names = [
          "snapshot",
          "status",
          "turn_start",
          "thinking_delta",
          "content_delta",
          "turn_complete",
          "message",
          "compaction",
          "error",
        ];
        for (const name of names)
          stream.addEventListener(name, (ev) => {
            if (!live || current !== generation.current || !("data" in ev))
              return;
            const payload = JSON.parse((ev as MessageEvent).data);
            const seq = ++sequence.current;
            setDetail((s) => applyEvent(s, name, payload));
            if (name === "status" || name === "turn_complete")
              qc.invalidateQueries({ queryKey: ["debates"] });
            if (name === "error" && payload.refresh_models)
              qc.invalidateQueries({ queryKey: ["models"] });
            if (name === "snapshot")
              apiFetch<Detail>(`/api/v1/debates/${id}`)
                .then((fresh) => {
                  if (!live || current !== generation.current) return;
                  setDetail((s) =>
                    sequence.current === seq
                      ? { ...fresh, error: s.error }
                      : {
                          ...s,
                          messages: merge(fresh.messages, s.messages),
                          compactions: merge(fresh.compactions, s.compactions),
                        },
                  );
                })
                .catch((e) => setError((e as Error).message));
          });
      })
      .catch((e) => {
        if (live) setError((e as Error).message);
      })
      .finally(() => {
        if (live) setBusy(false);
      });
    return () => {
      live = false;
      stream?.close();
    };
  }, [id]);
  useEffect(() => {
    if (pinned.current && feed.current)
      feed.current.scrollTop = feed.current.scrollHeight;
  }, [detail.messages, detail.active_turn]);
  async function run(task: () => Promise<unknown>) {
    setBusy(true);
    setError(null);
    setJump(null);
    try {
      await task();
      qc.invalidateQueries({ queryKey: ["debates"] });
    } catch (e) {
      setError((e as Error).message);
      if (
        e instanceof ApiError &&
        typeof e.details.active_debate_id === "string"
      )
        setJump(e.details.active_debate_id);
    } finally {
      setBusy(false);
    }
  }
  async function save() {
    const endpoint = id ? `/api/v1/debates/${id}` : "/api/v1/debates";
    const d = await apiFetch<Debate>(endpoint, {
      method: id ? "PATCH" : "POST",
      json: draft,
    });
    if (!id) select(d.id);
    else setDetail((s) => ({ ...s, debate: d }));
    return d;
  }
  function control(action: string, json?: unknown, saveFirst = false) {
    return run(async () => {
      const d = saveFirst ? await save() : detail.debate;
      if (!d) return;
      const result = await apiFetch<Debate>(
        `/api/v1/debates/${d.id}/${action}`,
        { method: "POST", json },
      );
      if (result.id) setDetail((s) => ({ ...s, debate: result }));
    });
  }
  function patch(p: Partial<Draft>) {
    setDraft((d) => ({ ...d, ...p }));
  }
  const promptCallbacks = {
    savedPrompts: prompts.data?.items ?? [],
    onSavePrompt: (name: string, content: string, pid?: string) =>
      run(async () => {
        await apiFetch(pid ? `/api/v1/prompts/${pid}` : "/api/v1/prompts", {
          method: pid ? "PATCH" : "POST",
          json: { name, content, style_category: "custom" },
        });
        qc.invalidateQueries({ queryKey: ["prompts"] });
      }),
    onDeletePrompt: (pid: string) =>
      run(async () => {
        await apiFetch(`/api/v1/prompts/${pid}`, { method: "DELETE" });
        qc.invalidateQueries({ queryKey: ["prompts"] });
      }),
  };
  async function exportFile(format: "md" | "json") {
    if (!id) return;
    await run(async () => {
      const response = await fetch(
        `/api/v1/debates/${id}/export?format=${format}&include_thinking=${includeThinking}&include_stats=${includeStats}`,
        { credentials: "same-origin" },
      );
      if (!response.ok) throw new Error("Export failed. Reload and try again.");
      const url = URL.createObjectURL(await response.blob());
      const a = document.createElement("a");
      a.href = url;
      a.download = `${id}.${format}`;
      a.click();
      URL.revokeObjectURL(url);
      setExportOpen(false);
    });
  }
  const status = detail.debate?.status ?? "draft";
  const running = status === "running";
  const panelB = (
    <ModelPanel
      title="Model B"
      config={draft.model_b_config}
      onChange={(c) => patch({ model_b_config: c as Participant })}
      models={models.data?.models ?? []}
      context={detail.debate?.model_b_ctx_loaded}
      used={lastContext(detail.messages, "B")}
      preview={preview.data?.B}
      {...promptCallbacks}
    />
  );
  const panelA = (
    <ModelPanel
      title="Model A"
      config={draft.model_a_config}
      onChange={(c) => patch({ model_a_config: c as Participant })}
      models={models.data?.models ?? []}
      context={detail.debate?.model_a_ctx_loaded}
      used={lastContext(detail.messages, "A")}
      preview={preview.data?.A}
      {...promptCallbacks}
    />
  );
  return (
    <AppShell
      app={{ id: "ai-debate", name: "ai-debate", version: "2.0.5", logo: <img src="/favicon.svg" alt="" className="size-6" /> }}
      width="full"
      current="/"
      nav={[]}
      commands={[
        {
          id: "new",
          label: "New debate",
          icon: "add",
          run: () => select(null),
        },
        {
          id: "history",
          label: "Debate history",
          icon: "history",
          run: () => setHistoryOpen(true),
        },
      ]}
      headerExtra={
        <div className="flex flex-wrap gap-2">
          <Button onClick={() => setHistoryOpen(true)}>History</Button>
          <Button onClick={() => setSettingsOpen(true)}>Preferences</Button>
          {session.user?.is_admin && (
            <Button onClick={() => setAdminOpen(true)}>Admin</Button>
          )}
        </div>
      }
    >
      <div className="mb-3 flex gap-2 xl:hidden">
        <Button onClick={() => setModelDrawer("A")}>Model A settings</Button>
        <Button onClick={() => setModelDrawer("B")}>Model B settings</Button>
      </div>
      <PageHeader
        title="Live model debate arena"
        description="Two perspectives, one conversation."
        actions={
          <>
            <Button
              onClick={() => models.refetch()}
              loading={models.isFetching}
            >
              Refresh models
            </Button>
            <Button icon="add" onClick={() => select(null)}>
              New debate
            </Button>
          </>
        }
      />
      {(error || detail.error || detail.debate?.last_error) && (
        <Alert tone="danger" title="The debate needs attention">
          {error || detail.error || detail.debate?.last_error}
          {jump && (
            <Button onClick={() => select(jump)}>
              Open your active debate
            </Button>
          )}
        </Alert>
      )}
      {models.error && (
        <Alert tone="warning" title="Models could not load">
          {models.error.message}
          <Button onClick={() => models.refetch()}>Try again</Button>
        </Alert>
      )}
      <div className="workspace">
        <div className="hidden xl:block">{panelA}</div>
        <div className="flex min-w-0 flex-col gap-4">
          <Card
            title={
              <span className="flex flex-wrap items-center gap-2">
                Debate <Badge>{status.replaceAll("_", " ")}</Badge>
              </span>
            }
          >
            <div className="flex flex-col gap-3">
              <Field label="Debate title">
                <Input
                  maxLength={200}
                  value={draft.title}
                  onChange={(e) => patch({ title: e.target.value })}
                />
              </Field>
              <Field label="Scene or topic">
                <TextArea
                  maxLength={8000}
                  rows={3}
                  value={draft.scene_prompt}
                  onChange={(e) => patch({ scene_prompt: e.target.value })}
                />
              </Field>
              <Accordion
                items={[
                  {
                    value: "limits",
                    title: "Limits, opening speaker and compaction",
                    content: (
                      <div className="grid gap-3 sm:grid-cols-2">
                        <Field label="Opening speaker">
                          <Select
                            value={draft.first_speaker}
                            onValueChange={(first_speaker) =>
                              patch({ first_speaker })
                            }
                            options={[
                              { value: "A", label: "Model A" },
                              { value: "B", label: "Model B" },
                              { value: "random", label: "Random" },
                            ]}
                          />
                        </Field>
                        <NumberField
                          label="Turn limit"
                          value={draft.turn_limit}
                          min={1}
                          max={200}
                          onChange={(turn_limit) => patch({ turn_limit })}
                        />
                        <NumberField
                          label="Time limit in seconds"
                          value={draft.time_limit_seconds}
                          min={10}
                          max={7200}
                          onChange={(time_limit_seconds) =>
                            patch({ time_limit_seconds })
                          }
                        />
                        <NumberField
                          label="Compaction threshold"
                          value={draft.auto_compact_threshold}
                          min={0.3}
                          max={0.98}
                          step={0.01}
                          onChange={(v) =>
                            patch({ auto_compact_threshold: v ?? 0.78 })
                          }
                        />
                        <NumberField
                          label="Recent turns to keep"
                          value={draft.keep_recent_turns}
                          min={1}
                          max={20}
                          onChange={(v) => patch({ keep_recent_turns: v ?? 4 })}
                        />
                        <Checkbox
                          label="Save thinking visibility with this debate"
                          checked={draft.show_thinking}
                          onCheckedChange={(show_thinking) =>
                            patch({ show_thinking })
                          }
                        />
                      </div>
                    ),
                  },
                ]}
              />
              <div className="flex flex-wrap items-center gap-2">
                <Button onClick={() => run(save)} disabled={busy}>
                  Save settings
                </Button>
                <Button
                  variant="primary"
                  disabled={
                    busy ||
                    running ||
                    !draft.model_a_config.model_id ||
                    !draft.model_b_config.model_id
                  }
                  onClick={() =>
                    control(
                      status === "draft" ? "start" : "resume",
                      undefined,
                      true,
                    )
                  }
                >
                  {status === "draft" ? "Start" : "Resume"}
                </Button>
                <Button
                  disabled={busy || !running}
                  onClick={() => control("pause")}
                >
                  Pause
                </Button>
                <Button disabled={busy || !id} onClick={() => control("stop")}>
                  Stop
                </Button>
                <Button
                  disabled={busy || !id}
                  onClick={() => control("compact")}
                >
                  Compact context
                </Button>
                <Button
                  disabled={busy || !id}
                  onClick={() =>
                    run(async () => {
                      const d = await apiFetch<Debate>(
                        `/api/v1/debates/${id}/fork`,
                        { method: "POST", json: { swap_sides: false } },
                      );
                      select(d.id);
                    })
                  }
                >
                  Duplicate
                </Button>
                <Button
                  disabled={busy || !id}
                  onClick={() =>
                    run(async () => {
                      const d = await apiFetch<Debate>(
                        `/api/v1/debates/${id}/fork`,
                        { method: "POST", json: { swap_sides: true } },
                      );
                      select(d.id);
                    })
                  }
                >
                  Fork and swap sides
                </Button>
                <Button disabled={!id} onClick={() => setExportOpen(true)}>
                  Export
                </Button>
                <Button
                  disabled={!id}
                  variant="ghost"
                  onClick={() => setDeleteTarget(id)}
                >
                  Delete
                </Button>
              </div>
              <p className="text-xs text-text-muted">
                {
                  detail.messages.filter(
                    (m) => m.sender === "A" || m.sender === "B",
                  ).length
                }{" "}
                model turns ·{" "}
                {Math.round(detail.debate?.elapsed_active_seconds ?? 0)} active
                seconds
              </p>
              <Accordion
                items={[
                  {
                    value: "continue",
                    title: "Continue with more turns or time",
                    content: (
                      <div className="flex flex-col gap-3">
                        <div className="flex flex-wrap gap-2">
                          <Button
                            disabled={busy || !id}
                            onClick={() =>
                              control("continue", { add_turns: 5 }, true)
                            }
                          >
                            +5 turns
                          </Button>
                          <Button
                            disabled={busy || !id}
                            onClick={() =>
                              control("continue", { add_turns: 10 }, true)
                            }
                          >
                            +10 turns
                          </Button>
                          <Button
                            disabled={busy || !id}
                            onClick={() =>
                              control("continue", { add_seconds: 300 }, true)
                            }
                          >
                            +5 minutes
                          </Button>
                        </div>
                        <Field label="Additional turns">
                          <Input
                            type="number"
                            min={1}
                            max={100}
                            value={continueTurns}
                            onChange={(e) => setContinueTurns(e.target.value)}
                          />
                        </Field>
                        <Button
                          disabled={!id || busy}
                          onClick={() =>
                            control(
                              "continue",
                              { add_turns: Number(continueTurns) },
                              true,
                            )
                          }
                        >
                          Add turns and continue
                        </Button>
                        <Field label="Additional minutes">
                          <Input
                            type="number"
                            min={1}
                            max={60}
                            value={continueMinutes}
                            onChange={(e) => setContinueMinutes(e.target.value)}
                          />
                        </Field>
                        <Button
                          disabled={!id || busy}
                          onClick={() =>
                            control(
                              "continue",
                              { add_seconds: Number(continueMinutes) * 60 },
                              true,
                            )
                          }
                        >
                          Add time and continue
                        </Button>
                      </div>
                    ),
                  },
                ]}
              />
              <Checkbox
                checked={draft.narrator_enabled}
                onCheckedChange={(narrator_enabled) =>
                  patch({ narrator_enabled })
                }
                label="Enable third action narrator"
              />
              {draft.narrator_enabled && (
                <>
                  <Field label="Narrator cadence">
                    <Select
                      value={draft.narrator_cadence_mode}
                      onValueChange={(narrator_cadence_mode) =>
                        patch({ narrator_cadence_mode })
                      }
                      options={[
                        { value: "every_turn", label: "After every turn" },
                        { value: "every_n", label: "Every N turns" },
                        {
                          value: "random_1_to_n",
                          label: "Random 1 to N turns",
                        },
                      ]}
                    />
                  </Field>
                  {draft.narrator_cadence_mode !== "every_turn" && (
                    <NumberField
                      label="Narrator N"
                      value={draft.narrator_cadence_n}
                      min={1}
                      max={20}
                      onChange={(v) => patch({ narrator_cadence_n: v ?? 1 })}
                    />
                  )}
                  <ModelPanel
                    title="Narrator"
                    config={draft.narrator_config}
                    onChange={(c) => patch({ narrator_config: c as Narrator })}
                    models={models.data?.models ?? []}
                    context={detail.debate?.narrator_ctx_loaded}
                    used={lastContext(detail.messages, "narrator")}
                    preview={preview.data?.narrator}
                  />
                </>
              )}
            </div>
          </Card>
          <Card
            title="Debate feed"
            actions={
              <Checkbox
                checked={showThinking}
                onCheckedChange={(v) => {
                  setShowThinking(v);
                  patch({ show_thinking: v });
                }}
                label="Show thinking"
              />
            }
          >
            <div
              ref={feed}
              className="flex max-h-screen flex-col gap-3 overflow-auto"
              role="log"
              aria-live="polite"
              onScroll={(e) => {
                const el = e.currentTarget;
                pinned.current =
                  el.scrollHeight - el.scrollTop - el.clientHeight < 80;
              }}
            >
              {!detail.messages.length && !detail.active_turn && (
                <EmptyState
                  title="The floor is open"
                  description="Choose two models, set their positions, and start the debate."
                />
              )}
              {detail.messages.map((m) => (
                <div key={m.id}>
                  <Transcript
                    message={m}
                    thinking={showThinking}
                    a={draft.model_a_config.label}
                    b={draft.model_b_config.label}
                  />
                  {detail.compactions
                    .filter((c) => c.through_message_id === m.id)
                    .map((c) => (
                      <Card key={c.id} title="Context compacted">
                        <Accordion
                          items={[
                            {
                              value: c.id,
                              title: c.trigger_reason.replaceAll("_", " "),
                              content: <Markdown>{c.summary_text}</Markdown>,
                            },
                          ]}
                        />
                      </Card>
                    ))}
                </div>
              ))}
              {detail.active_turn && (
                <Card
                  title={`${detail.active_turn.speaker === "A" ? "Model A" : detail.active_turn.speaker === "B" ? "Model B" : "Narrator"} is speaking`}
                >
                  {showThinking &&
                    detail.active_turn.thinking &&
                    (detail.active_turn.content ? (
                      <Accordion
                        items={[
                          {
                            value: "thinking",
                            title: "Thinking",
                            content: (
                              <pre className="whitespace-pre-wrap break-words text-sm">
                                {detail.active_turn.thinking}
                              </pre>
                            ),
                          },
                        ]}
                      />
                    ) : (
                      <p className="whitespace-pre-wrap text-sm text-text-muted">
                        {detail.active_turn.thinking}
                      </p>
                    ))}
                  <Markdown>{detail.active_turn.content}</Markdown>
                  <p className="text-xs text-text-muted">
                    {detail.active_turn.status_hint ?? "Streaming…"}
                  </p>
                </Card>
              )}
            </div>
          </Card>
          <Card title="Moderator">
            <PromptBox
              placeholder="Interject as moderator"
              disabled={!id || busy}
              onSend={(content) => control("interject", { content })}
            />
            <p className="mt-2 text-xs text-text-muted">
              During a turn, interjections queue for the next turn.
            </p>
          </Card>
        </div>
        <div className="hidden xl:block">{panelB}</div>
      </div>
      <Modal
        open={historyOpen}
        onOpenChange={setHistoryOpen}
        title="Debate history"
      >
        <div className="flex flex-col gap-3">
          {history.isPending && <Skeleton lines={4} />}
          {history.error && (
            <Alert tone="danger" title="History could not load">
              {history.error.message}
            </Alert>
          )}
          {history.data?.pages
            .flatMap((p) => p.items)
            .map((d) => (
              <Card key={d.id} title={d.title}>
                <p className="text-sm text-text-muted">
                  {d.status} · {d.message_count} messages
                </p>
                <div className="mt-2 flex flex-wrap gap-2">
                  <Button onClick={() => select(d.id)}>Open debate</Button>
                  <Button onClick={() => setDeleteTarget(d.id)}>Delete</Button>
                </div>
              </Card>
            ))}
          {history.hasNextPage && (
            <Button
              loading={history.isFetchingNextPage}
              onClick={() => history.fetchNextPage()}
            >
              Load older debates
            </Button>
          )}
        </div>
      </Modal>
      <Modal
        open={settingsOpen}
        onOpenChange={setSettingsOpen}
        title="Preferences"
      >
        <ThemePicker />
        <div className="mt-4">
          <Checkbox
            checked={showThinking}
            onCheckedChange={setShowThinking}
            label="Show thinking by default"
          />
        </div>
      </Modal>
      <Modal
        open={exportOpen}
        onOpenChange={setExportOpen}
        title="Export transcript"
        footer={
          <>
            <Button onClick={() => exportFile("md")}>Download Markdown</Button>
            <Button onClick={() => exportFile("json")}>Download JSON</Button>
          </>
        }
      >
        <div className="flex flex-col gap-3">
          <Checkbox
            checked={includeThinking}
            onCheckedChange={setIncludeThinking}
            label="Include thinking"
          />
          <Checkbox
            checked={includeStats}
            onCheckedChange={setIncludeStats}
            label="Include statistics"
          />
        </div>
      </Modal>
      <ConfirmDialog
        open={!!deleteTarget}
        onOpenChange={(v) => !v && setDeleteTarget(null)}
        title="Delete this debate?"
        message="The transcript and compactions will be deleted."
        confirmLabel="Delete debate"
        danger
        onConfirm={async () => {
          await apiFetch(`/api/v1/debates/${deleteTarget}`, {
            method: "DELETE",
          });
          if (deleteTarget === id) select(null);
          setDeleteTarget(null);
          qc.invalidateQueries({ queryKey: ["debates"] });
        }}
      />
      <Modal open={adminOpen} onOpenChange={setAdminOpen} title="Admin">
        <div className="flex flex-col gap-3">
          <p>
            Accounts, groups and OIDC settings are managed centrally in
            auth.jpk.sh. Model access uses the signed-in person's token.
          </p>
          <Button
            onClick={() =>
              run(async () => {
                const r = await apiFetch<{ models: number }>(
                  "/api/v1/admin/test-connection",
                  { method: "POST" },
                );
                toast({
                  tone: "success",
                  title: `Connection works: ${r.models} models`,
                });
              })
            }
          >
            Test connection
          </Button>
          <Button
            variant="danger"
            onClick={() =>
              run(() =>
                apiFetch("/api/v1/admin/force-stop", { method: "POST" }),
              )
            }
          >
            Force-stop active debate
          </Button>
        </div>
      </Modal>
      <Drawer
        open={modelDrawer === "A"}
        onOpenChange={(v) => !v && setModelDrawer(null)}
        title="Model A settings"
      >
        {panelA}
      </Drawer>
      <Drawer
        open={modelDrawer === "B"}
        onOpenChange={(v) => !v && setModelDrawer(null)}
        title="Model B settings"
      >
        {panelB}
      </Drawer>
    </AppShell>
  );
}
function NumberField({
  label,
  value,
  min,
  max,
  step = 1,
  onChange,
}: {
  label: string;
  value: number | null;
  min: number;
  max: number;
  step?: number;
  onChange: (v: number | null) => void;
}) {
  return (
    <Field label={label} help="Leave empty for no limit, where supported.">
      <Input
        type="number"
        value={value ?? ""}
        min={min}
        max={max}
        step={step}
        onChange={(e) =>
          onChange(e.target.value === "" ? null : Number(e.target.value))
        }
      />
    </Field>
  );
}
function Transcript({
  message: m,
  thinking,
  a,
  b,
}: {
  message: Message;
  thinking: boolean;
  a: string;
  b: string;
}) {
  return (
    <Card
      title={`Turn ${m.turn_index} · ${m.sender === "A" ? a || "Model A" : m.sender === "B" ? b || "Model B" : m.sender === "narrator" ? "Narrator" : "Moderator"}`}
    >
      <Markdown>{m.content}</Markdown>
      {thinking && m.thinking && (
        <Accordion
          items={[
            {
              value: m.id,
              title: "Thinking",
              content: (
                <pre className="whitespace-pre-wrap break-words text-sm">
                  {m.thinking}
                </pre>
              ),
            },
          ]}
        />
      )}
      {m.sender !== "moderator" && (
        <p className="mt-2 text-xs text-text-muted">
          {m.model_id} · {m.completion_tokens ?? "?"} tokens ·{" "}
          {m.tokens_per_sec ?? "?"} tok/s ·{" "}
          {m.duration_ms === null ? "?" : (m.duration_ms / 1000).toFixed(1)}s ·{" "}
          {m.answered_node ?? ""}
        </p>
      )}
    </Card>
  );
}
function historyUrl(id: string | null) {
  const url = new URL(location.href);
  if (id) url.searchParams.set("debate", id);
  else url.searchParams.delete("debate");
  window.history.pushState({}, "", url);
}
function merge<T extends { id: string }>(a: T[], b: T[]) {
  const map = new Map(a.map((x) => [x.id, x]));
  for (const x of b) map.set(x.id, x);
  return [...map.values()];
}

function lastContext(messages: Message[], sender: string) {
  const m = [...messages].reverse().find((x) => x.sender === sender);
  return (m?.prompt_tokens ?? 0) + (m?.completion_tokens ?? 0);
}
