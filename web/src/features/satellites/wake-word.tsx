/**
 * The household's wake word, on the satellites page: one word for every device, by default the assistant's name.
 * With its variants (other spellings that wake a device too) and its sensitivity. Until a model trained for it is
 * uploaded, devices spot it as keywords and wake more often by mistake: the section says so and leads to the
 * documentation. How each device listens for it shows on its card (`WakeState`).
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AudioLines, ExternalLink, FileUp } from "lucide-react";
import { type FormEvent, useRef, useState } from "react";
import { toast } from "sonner";
import {
  api,
  keys,
  type SatelliteWake,
  type WakeEngine,
  type WakeSensitivity,
  type WakeWord,
  wakeWordQuery,
} from "@/api";
import { wakeSensitivityValues } from "@/api/schema.gen";
import { Choice } from "@/components/choice";
import { Confirm } from "@/components/confirm";
import { Field } from "@/components/field";
import { FormActions } from "@/components/form-actions";
import { IconTile } from "@/components/marks";
import { useNotify } from "@/components/notices";
import { FormDialog } from "@/components/overlay-form";
import { Fact, Facts, Section } from "@/components/page";
import { Failure, FormError, Loading, Notice } from "@/components/states";
import { Status, type StatusTone, Tag } from "@/components/status";
import { Button, buttonVariants } from "@/components/ui/button";
import {
  Combobox,
  ComboboxChip,
  ComboboxChips,
  ComboboxChipsInput,
  ComboboxContent,
  ComboboxItem,
  ComboboxList,
  ComboboxValue,
  useComboboxAnchor,
} from "@/components/ui/combobox";
import { Input } from "@/components/ui/input";
import { useLocale, useT } from "@/i18n";
import { docsUrl } from "@/lib/docs";
import { useCan } from "@/lib/session";
import { fileSize } from "@/lib/time";

const DOCS = "satellites#wake-word";
const MODEL_LIMIT = 20_000_000; // bytes: what the server takes

const SENSITIVITY: Record<WakeSensitivity, string> = {
  low: "wake-sensitivity-low",
  balanced: "wake-sensitivity-balanced",
  high: "wake-sensitivity-high",
};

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
  return (
    <Section title={t("wake-title")} aside={<ChangeWord wake={wake.data} />}>
      <WordCard wake={wake.data} />
    </Section>
  );
}

/** How a device says it listens for the household's word, on its card: its engine, and why it could not use the model. */
export function WakeState({ wake }: { wake: SatelliteWake }) {
  const t = useT();
  if (!wake.same_word) return <Status tone="pending">{t("wake-device-other-word")}</Status>;
  const { tone, label } = ENGINE[wake.engine];
  return (
    <>
      <Status tone={wake.error ? "error" : tone}>{t(label)}</Status>
      {wake.error ? (
        <span className="w-full break-words text-micro">{t("wake-device-error", { error: wake.error })}</span>
      ) : null}
    </>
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
        <Fact term={t("wake-fact-sensitivity")}>{t(SENSITIVITY[wake.sensitivity])}</Fact>
        {model ? (
          <Fact term={t("wake-fact-model")}>
            <span className="font-mono text-meta">{model.format}</span>
            <span className="tabular text-ink-muted"> · {fileSize(model.size)}</span>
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

function useSaved() {
  const queryClient = useQueryClient();
  return (wake: WakeWord) => {
    queryClient.setQueryData(keys.wakeWord, wake);
    void queryClient.invalidateQueries({ queryKey: keys.satellites, exact: true }); // whether devices follow it
  };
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
  const [variants, setVariants] = useState(wake.variants);
  const [sensitivity, setSensitivity] = useState(wake.sensitivity);
  const save = useMutation({
    mutationFn: () => api.setWakeWord({ word: word.trim(), variants, sensitivity }),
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
        <Variants id="wake-variants" value={variants} onChange={setVariants} />
      </Field>
      <Field label={t("wake-sensitivity-label")} htmlFor="wake-sensitivity" hint={t("wake-sensitivity-hint")}>
        <Choice
          id="wake-sensitivity"
          value={sensitivity}
          options={wakeSensitivityValues.map((s) => ({ value: s, label: t(SENSITIVITY[s]) }))}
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

/** The variants as chips: a typed spelling is added with Enter, a chip removed with its cross. */
function Variants({ id, value, onChange }: { id: string; value: string[]; onChange: (value: string[]) => void }) {
  const t = useT();
  const anchor = useComboboxAnchor();
  const [typed, setTyped] = useState("");
  const adding = typed.trim();
  // what is being typed comes first, so Enter adds it rather than a chip it happens to match
  const items = adding && !value.includes(adding) ? [adding, ...value] : value;
  return (
    <Combobox
      multiple
      items={items}
      value={value}
      inputValue={typed}
      onInputValueChange={setTyped}
      onValueChange={(next: string[]) => {
        onChange(next);
        setTyped("");
      }}
      autoHighlight
    >
      <ComboboxChips ref={anchor}>
        <ComboboxValue>
          {(chosen: string[]) =>
            chosen.map((v) => (
              <ComboboxChip key={v} aria-label={v}>
                {v}
              </ComboboxChip>
            ))
          }
        </ComboboxValue>
        <ComboboxChipsInput id={id} maxLength={64} autoComplete="off" />
      </ComboboxChips>
      <ComboboxContent anchor={anchor}>
        <ComboboxList>
          {(item: string) => (
            <ComboboxItem key={item} value={item}>
              {value.includes(item) ? item : t("wake-variant-add", { variant: item })}
            </ComboboxItem>
          )}
        </ComboboxList>
      </ComboboxContent>
    </Combobox>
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
    mutationFn: (file: File) => api.uploadWakeModel(format.trim(), file),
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
        if (model) upload.mutate(model);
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

/** A model file to pick, behind a button: its name and size once picked; one over the server's limit is refused. */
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
          onChange={(event) => {
            const picked = event.target.files?.[0] ?? null;
            event.target.value = ""; // the same file can be picked again
            if (picked && picked.size > MODEL_LIMIT) {
              toast.error(t("wake-model-too-large", { name: picked.name, limit: fileSize(MODEL_LIMIT) }));
              return;
            }
            onPick(picked);
          }}
        />
        <Button type="button" variant="outline" size="sm" onClick={() => picker.current?.click()}>
          {t("wake-pick")}
        </Button>
        <span className="min-w-0 break-words font-mono text-meta text-ink-muted">
          {file ? `${file.name} · ${fileSize(file.size)}` : t("wake-none-picked")}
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
