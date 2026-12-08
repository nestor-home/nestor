/**
 * The household's wake word, on the satellites page: one word for every device, by default the assistant's name.
 * With its variants (other spellings that wake a device too) and its sensitivity. Until a model trained for it is
 * uploaded, devices spot it as keywords and wake more often by mistake: the section says so and leads to the
 * documentation. Then, how each device that hears says it listens for the word.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AudioLines, ExternalLink, FileUp } from "lucide-react";
import { type FormEvent, useRef, useState } from "react";
import { api, type DeviceWake, keys, type WakeEngine, type WakeWord, wakeWordQuery } from "@/api";
import { Choice } from "@/components/choice";
import { Confirm } from "@/components/confirm";
import { Field } from "@/components/field";
import { FormActions } from "@/components/form-actions";
import { IconTile } from "@/components/marks";
import { useNotify } from "@/components/notices";
import { FormDialog } from "@/components/overlay-form";
import { Fact, Facts, RowList, Section } from "@/components/page";
import { Failure, FormError, Loading, Notice } from "@/components/states";
import { Status, type StatusTone, Tag } from "@/components/status";
import { Button, buttonVariants } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useLocale, useT } from "@/i18n";
import { docsUrl } from "@/lib/docs";
import { deviceName } from "@/lib/labels";
import { useCan } from "@/lib/session";

const DOCS = "satellites#wake-word";

/** The sensitivities the admin offers: fewer false wakes, balanced, wakes more easily. */
const LEVELS = ["0.3", "0.5", "0.7"] as const;
type Level = (typeof LEVELS)[number];
const SENSITIVITY: Record<Level, string> = {
  "0.3": "wake-sensitivity-low",
  "0.5": "wake-sensitivity-balanced",
  "0.7": "wake-sensitivity-high",
};

/** The offered level nearest to a sensitivity set elsewhere. */
function level(sensitivity: number): Level {
  return LEVELS.reduce((best, l) =>
    Math.abs(Number(l) - sensitivity) < Math.abs(Number(best) - sensitivity) ? l : best,
  );
}

/** Variants as typed, comma-separated: each one tidied, the empty ones dropped. */
function variantsOf(typed: string): string[] {
  return typed
    .split(",")
    .map((v) => v.trim().split(/\s+/).join(" "))
    .filter(Boolean);
}

/** How a device listens, as a state: a colour and a word. */
const ENGINE: Record<WakeEngine, { tone: StatusTone; label: string }> = {
  model: { tone: "ok", label: "wake-engine-model" },
  keywords: { tone: "attention", label: "wake-engine-keywords" },
  none: { tone: "idle", label: "wake-engine-none" },
};

export function WakeWordSection() {
  const t = useT();
  const manages = useCan("satellites:write");
  const wake = useQuery({ ...wakeWordQuery, enabled: manages });
  if (!manages) return null;
  if (wake.isPending) return <Loading lines={2} />;
  if (wake.isError) return <Failure error={wake.error} retry={() => void wake.refetch()} />;
  const { data } = wake;
  return (
    <Section title={t("wake-title")} aside={<ChangeWord wake={data} />}>
      <div className="grid gap-3">
        <WordCard wake={data} />
        {data.devices.length ? <Devices devices={data.devices} /> : null}
      </div>
    </Section>
  );
}

/** The word, its variants and sensitivity, what devices spot it with, and the warning while it has no model. */
function WordCard({ wake }: { wake: WakeWord }) {
  const t = useT();
  const { locale } = useLocale();
  const model = wake.model;
  return (
    <div className="surface grid gap-4 p-5">
      <div className="flex items-start gap-3.5">
        <IconTile icon={AudioLines} tone={model ? "sage" : "amber"} />
        <div className="min-w-0 flex-1">
          <p className="font-serif text-[1.35rem] leading-tight text-ink">{wake.word}</p>
          <p className="text-meta text-ink-muted">
            {model ? t("wake-with-model", { format: model.format }) : t("wake-as-keywords")}
          </p>
        </div>
      </div>
      <Facts>
        {wake.variants.length ? (
          <Fact term={t("wake-fact-variants")}>
            <span className="flex flex-wrap gap-1.5">
              {wake.variants.map((v) => (
                <Tag key={v}>{v}</Tag>
              ))}
            </span>
          </Fact>
        ) : null}
        <Fact term={t("wake-fact-sensitivity")}>{t(SENSITIVITY[level(wake.sensitivity)])}</Fact>
        {model ? (
          <Fact term={t("wake-fact-model")}>
            <span className="font-mono text-meta">{model.format}</span>
            <span className="tabular text-ink-muted"> · {t("wake-model-size", { megabytes: model.size / 1e6 })}</span>
          </Fact>
        ) : null}
      </Facts>
      {model ? null : <Notice tone="attention">{t("wake-no-model", { word: wake.word })}</Notice>}
      <div className="flex flex-wrap items-center gap-2">
        <UploadModel wake={wake} />
        {model ? <RemoveModel /> : null}
        <a
          href={docsUrl(DOCS, locale)}
          target="_blank"
          rel="noreferrer"
          className={buttonVariants({ variant: "ghost", size: "sm" })}
        >
          {t("wake-docs")}
          <ExternalLink aria-hidden="true" />
        </a>
      </div>
    </div>
  );
}

/** How each device that hears says it listens for the word. */
function Devices({ devices }: { devices: DeviceWake[] }) {
  const t = useT();
  return (
    <RowList aria-label={t("wake-devices")}>
      {devices.map((d) => (
        <li key={d.device_id} className="flex flex-wrap items-center gap-x-4 gap-y-1.5 px-5 py-3.5">
          <div className="min-w-0 flex-1 basis-48">
            <p className="font-medium text-ink">{deviceName({ id: d.device_id, name: d.name })}</p>
            {d.error ? <p className="text-micro text-ink-muted">{t("wake-device-error", { error: d.error })}</p> : null}
          </div>
          <DeviceState device={d} />
        </li>
      ))}
    </RowList>
  );
}

function DeviceState({ device: d }: { device: DeviceWake }) {
  const t = useT();
  if (d.engine === null || !d.current) return <Status tone="pending">{t("wake-engine-waiting")}</Status>;
  const { tone, label } = ENGINE[d.engine];
  return <Status tone={d.error ? "error" : tone}>{t(label)}</Status>;
}

function useSaved() {
  const queryClient = useQueryClient();
  return (wake: WakeWord) => queryClient.setQueryData(keys.wakeWord, wake);
}

/** Change the word: a model trained for the old one goes with it. */
function ChangeWord({ wake }: { wake: WakeWord }) {
  const t = useT();
  return (
    <FormDialog
      title={t("wake-change-title")}
      description={t(wake.model ? "wake-change-drops-model" : "wake-change-description")}
      trigger={
        <Button variant="outline" size="sm">
          {t("wake-change")}
        </Button>
      }
    >
      {(close) => <WordForm wake={wake} onDone={close} />}
    </FormDialog>
  );
}

function WordForm({ wake, onDone }: { wake: WakeWord; onDone: () => void }) {
  const t = useT();
  const notify = useNotify();
  const saved = useSaved();
  const [word, setWord] = useState(wake.word);
  const [variants, setVariants] = useState(wake.variants.join(", "));
  const [sensitivity, setSensitivity] = useState<Level>(level(wake.sensitivity));
  const save = useMutation({
    mutationFn: () => api.setWakeWord({ word, variants: variantsOf(variants), sensitivity: Number(sensitivity) }),
    onSuccess: (next) => {
      saved(next);
      notify(t("wake-changed", { word: next.word }));
      onDone();
    },
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (word.trim()) save.mutate();
  };
  return (
    <form onSubmit={submit} className="grid gap-5">
      <Field label={t("wake-word-label")} htmlFor="wake-word" hint={t("wake-word-hint", { word: wake.default_word })}>
        <Input
          id="wake-word"
          value={word}
          maxLength={64}
          autoComplete="off"
          onChange={(event) => setWord(event.target.value)}
        />
      </Field>
      <Field label={t("wake-variants-label")} htmlFor="wake-variants" hint={t("wake-variants-hint")}>
        <Input
          id="wake-variants"
          value={variants}
          autoComplete="off"
          onChange={(event) => setVariants(event.target.value)}
        />
      </Field>
      <Field label={t("wake-sensitivity-label")} htmlFor="wake-sensitivity" hint={t("wake-sensitivity-hint")}>
        <Choice
          id="wake-sensitivity"
          value={sensitivity}
          options={LEVELS.map((l) => ({ value: l, label: t(SENSITIVITY[l]) }))}
          onChange={setSensitivity}
        />
      </Field>
      <FormError error={save.error} />
      <FormActions>
        <Button type="submit" disabled={!word.trim() || save.isPending}>
          {t("wake-change-save")}
        </Button>
      </FormActions>
    </form>
  );
}

/** Upload a model trained elsewhere for the word, with its format. */
function UploadModel({ wake }: { wake: WakeWord }) {
  const t = useT();
  return (
    <FormDialog
      title={t("wake-upload-title")}
      description={t("wake-upload-description", { word: wake.word })}
      trigger={
        <Button variant={wake.model ? "outline" : "accent"} size="sm">
          <FileUp aria-hidden="true" />
          {t(wake.model ? "wake-replace" : "wake-upload")}
        </Button>
      }
    >
      {(close) => <UploadForm onDone={close} />}
    </FormDialog>
  );
}

function UploadForm({ onDone }: { onDone: () => void }) {
  const t = useT();
  const notify = useNotify();
  const saved = useSaved();
  const [format, setFormat] = useState("");
  const [model, setModel] = useState<File | null>(null);
  const upload = useMutation({
    mutationFn: async () => {
      if (!model) throw new Error("no model");
      return api.uploadWakeModel({ format: format.trim(), model: await base64(model) });
    },
    onSuccess: (next) => {
      saved(next);
      notify(t("wake-uploaded", { word: next.word }));
      onDone();
    },
  });
  return (
    <form
      className="grid gap-5"
      onSubmit={(event) => {
        event.preventDefault();
        upload.mutate();
      }}
    >
      <Field label={t("wake-format-label")} htmlFor="wake-format" hint={t("wake-format-hint")}>
        <Input
          id="wake-format"
          value={format}
          maxLength={64}
          autoComplete="off"
          spellCheck={false}
          className="font-mono"
          onChange={(event) => setFormat(event.target.value)}
        />
      </Field>
      <FilePick id="wake-model" label={t("wake-model-file")} file={model} onPick={setModel} />
      <FormError error={upload.error} />
      <FormActions>
        <Button type="submit" disabled={!model || !format.trim() || upload.isPending}>
          {t("wake-upload-save")}
        </Button>
      </FormActions>
    </form>
  );
}

/** A file to pick, behind a button: the name once picked. */
function FilePick({
  id,
  label,
  file,
  onPick,
}: {
  id: string;
  label: string;
  file: File | null;
  onPick: (file: File | null) => void;
}) {
  const t = useT();
  const picker = useRef<HTMLInputElement>(null);
  return (
    <Field label={label} htmlFor={id}>
      <div className="flex flex-wrap items-center gap-3">
        <input
          ref={picker}
          id={id}
          type="file"
          className="hidden"
          onChange={(event) => onPick(event.target.files?.[0] ?? null)}
        />
        <Button type="button" variant="outline" size="sm" onClick={() => picker.current?.click()}>
          {t("wake-pick")}
        </Button>
        <span className="min-w-0 break-words font-mono text-meta text-ink-muted">
          {file?.name ?? t("wake-none-picked")}
        </span>
      </div>
    </Field>
  );
}

function RemoveModel() {
  const t = useT();
  const notify = useNotify();
  const saved = useSaved();
  return (
    <Confirm
      trigger={
        <Button variant="ghost" size="sm">
          {t("wake-remove")}
        </Button>
      }
      title={t("wake-remove-title")}
      confirm={t("wake-remove-confirm")}
      onConfirm={async () => {
        saved(await api.removeWakeModel());
        notify(t("wake-removed"));
      }}
    >
      {t("wake-remove-description")}
    </Confirm>
  );
}

/** A file's bytes in base64, as the API takes a model. */
async function base64(file: File): Promise<string> {
  const bytes = new Uint8Array(await file.arrayBuffer());
  let binary = "";
  for (let i = 0; i < bytes.length; i += 0x8000) binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(binary);
}
