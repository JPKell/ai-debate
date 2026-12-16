import {
  Accordion,
  Button,
  Card,
  Checkbox,
  Field,
  Input,
  Select,
  TextArea,
  UsageMeter,
} from "@jpkell/ui";
import { useState } from "react";
import type { Model, Narrator, Participant } from "./workspace";

interface Props {
  title: string;
  config: Participant | Narrator;
  models: Model[];
  onChange: (value: Participant | Narrator) => void;
  savedPrompts?: {
    id: string;
    name: string;
    content: string;
    style_category: string;
  }[];
  onSavePrompt?: (name: string, content: string, id?: string) => void;
  onDeletePrompt?: (id: string) => void;
  context?: number | null;
  used?: number;
  preview?: string;
}
export function ModelPanel({
  title,
  config: c,
  models,
  onChange,
  savedPrompts = [],
  onSavePrompt,
  onDeletePrompt,
  context,
  used = 0,
  preview,
}: Props) {
  const [name, setName] = useState("");
  const [selectedPrompt, setSelectedPrompt] = useState("__none");
  const patch = (p: Partial<Participant & Narrator>) =>
    onChange({ ...c, ...p });
  const model = models.find((m) => m.id === c.model_id);
  const options = models.map((m) => ({
    value: m.id,
    label: m.id,
    description: `${m.context_guaranteed ?? "?"}–${m.context_max ?? "?"} context${m.node_may_wake ? " · Node may wake" : ""}${m.is_adaptor ? " · Adaptor" : ""}`,
  }));
  if (c.model_id && !models.some((m) => m.id === c.model_id))
    options.push({
      value: c.model_id,
      label: c.model_id,
      description: "Currently unavailable",
    });
  return (
    <Card title={title}>
      <div className="flex flex-col gap-3">
        <Field label={`${title} model`}>
          <Select
            value={c.model_id || undefined}
            onValueChange={(model_id) =>
              patch({ model_id, reasoning_effort: null })
            }
            options={options}
            placeholder="Choose a chat model"
          />
        </Field>
        <p className="text-xs text-text-muted">
          {model
            ? `${model.context_guaranteed ?? "?"}–${model.context_max ?? "?"} context · loaded ${context ?? model.loaded_context ?? "?"}${model.node_may_wake ? " · Node may wake" : ""}${!model.supports_streaming ? " · Streaming unavailable" : ""}${model.is_adaptor ? " · Adaptor sampling guards apply" : ""}`
            : "Refresh models to check availability."}
        </p>
        {!!(context ?? model?.loaded_context ?? model?.context_guaranteed) && (
          <UsageMeter
            label={`${title} last turn context`}
            used={used}
            total={
              context ?? model?.loaded_context ?? model?.context_guaranteed ?? 1
            }
            unit="tokens"
          />
        )}
        <Field label={`${title} label`}>
          <Input
            value={c.label}
            maxLength={80}
            onChange={(e) => patch({ label: e.target.value })}
          />
        </Field>
        {"style" in c && (
          <>
            <Field label={`${title} style`}>
              <Select
                value={c.style}
                onValueChange={(style) => patch({ style })}
                options={[
                  "adversarial",
                  "cooperative",
                  "explorative",
                  "custom",
                ].map((value) => ({
                  value,
                  label: value[0].toUpperCase() + value.slice(1),
                }))}
              />
            </Field>
            <Field label={`${title} conviction`}>
              <Select
                value={c.conviction}
                onValueChange={(conviction) => patch({ conviction })}
                options={[
                  "immovable",
                  "firm",
                  "balanced",
                  "flexible",
                  "synthesis",
                ].map((value) => ({
                  value,
                  label:
                    value === "synthesis"
                      ? "Synthesis-seeking"
                      : value[0].toUpperCase() + value.slice(1),
                }))}
              />
            </Field>
            <Field label={`${title} side or position`}>
              <TextArea
                rows={3}
                maxLength={2000}
                value={c.side}
                onChange={(e) => patch({ side: e.target.value })}
              />
            </Field>
            {c.style === "custom" && (
              <>
                <Field label={`${title} custom style`}>
                  <TextArea
                    value={c.custom_prompt}
                    maxLength={4000}
                    onChange={(e) => patch({ custom_prompt: e.target.value })}
                  />
                </Field>
                <Field label={`${title} saved prompt`}>
                  <Select
                    value={selectedPrompt}
                    onValueChange={(id) => {
                      setSelectedPrompt(id);
                      const p = savedPrompts.find((x) => x.id === id);
                      if (p) {
                        patch({ custom_prompt: p.content });
                        setName(p.name);
                      }
                    }}
                    options={[
                      { value: "__none", label: "Choose a saved prompt" },
                      ...savedPrompts.map((p) => ({
                        value: p.id,
                        label: p.name,
                      })),
                    ]}
                  />
                </Field>
                <Field label={`${title} prompt name`}>
                  <Input
                    value={name}
                    maxLength={100}
                    onChange={(e) => setName(e.target.value)}
                  />
                </Field>
                <div className="flex flex-wrap gap-2">
                  <Button
                    disabled={!name.trim() || !c.custom_prompt.trim()}
                    onClick={() =>
                      onSavePrompt?.(
                        name,
                        c.custom_prompt,
                        selectedPrompt === "__none"
                          ? undefined
                          : selectedPrompt,
                      )
                    }
                  >
                    Save prompt
                  </Button>
                  <Button
                    disabled={selectedPrompt === "__none"}
                    onClick={() => {
                      onDeletePrompt?.(selectedPrompt);
                      setSelectedPrompt("__none");
                    }}
                  >
                    Delete prompt
                  </Button>
                </div>
              </>
            )}
            <Checkbox
              checked={c.dialogue_only}
              onCheckedChange={(dialogue_only) => patch({ dialogue_only })}
              label="Talk to the other model only"
            />
            <Checkbox
              checked={c.no_thoughts_as_actions}
              onCheckedChange={(no_thoughts_as_actions) =>
                patch({ no_thoughts_as_actions })
              }
              label="No thoughts as actions"
            />
            <Checkbox
              checked={c.no_self_narration}
              onCheckedChange={(no_self_narration) =>
                patch({ no_self_narration })
              }
              label="Let the narrator describe actions"
            />
          </>
        )}
        <Accordion
          multiple
          items={[
            {
              value: "sampling",
              title: "Sampling and thinking",
              content: (
                <div className="flex flex-col gap-3">
                  {(
                    ["temperature", "top_p", "max_tokens", "seed"] as const
                  ).map((key) => (
                    <Field
                      key={key}
                      label={`${title} ${key.replaceAll("_", " ")}`}
                      help={
                        key === "seed"
                          ? "Leave empty for a random seed."
                          : undefined
                      }
                    >
                      <Input
                        type="number"
                        step={
                          key === "temperature" || key === "top_p" ? 0.05 : 1
                        }
                        min={
                          key === "temperature"
                            ? 0
                            : key === "top_p"
                              ? 0.01
                              : key === "max_tokens"
                                ? 32
                                : undefined
                        }
                        max={
                          key === "temperature"
                            ? 2
                            : key === "top_p"
                              ? 1
                              : key === "max_tokens"
                                ? 32768
                                : undefined
                        }
                        value={c[key] ?? ""}
                        onChange={(e) =>
                          patch({
                            [key]:
                              e.target.value === "" && key === "seed"
                                ? null
                                : Number(e.target.value),
                          })
                        }
                      />
                    </Field>
                  ))}
                  <Field label={`${title} thinking mode`}>
                    <Select
                      value={c.thinking_mode}
                      onValueChange={(thinking_mode) =>
                        patch({ thinking_mode })
                      }
                      options={[
                        { value: "default", label: "Model default" },
                        { value: "on", label: "On" },
                        { value: "off", label: "Off" },
                      ]}
                    />
                  </Field>
                  <Field label={`${title} reasoning effort`}>
                    <Select
                      value={c.reasoning_effort ?? "__default"}
                      onValueChange={(v) =>
                        patch({
                          reasoning_effort: v === "__default" ? null : v,
                        })
                      }
                      options={[
                        { value: "__default", label: "Model default" },
                        ...(model?.reasoning_effort_levels ?? []).map(
                          (value) => ({ value, label: value }),
                        ),
                      ]}
                    />
                  </Field>
                </div>
              ),
            },
            {
              value: "system",
              title: "System prompt and preview",
              content: (
                <div className="flex flex-col gap-3">
                  <Field
                    label={`${title} system prompt ${"system_prompt" in c ? "" : "override"}`}
                  >
                    <TextArea
                      rows={6}
                      maxLength={8000}
                      value={
                        "system_prompt" in c
                          ? c.system_prompt
                          : c.system_prompt_override
                      }
                      onChange={(e) =>
                        patch(
                          "system_prompt" in c
                            ? { system_prompt: e.target.value }
                            : { system_prompt_override: e.target.value },
                        )
                      }
                    />
                  </Field>
                  <pre className="whitespace-pre-wrap break-words text-xs text-text-muted">
                    {preview ||
                      "The composed prompt appears after you edit the settings."}
                  </pre>
                </div>
              ),
            },
          ]}
        />
      </div>
    </Card>
  );
}
