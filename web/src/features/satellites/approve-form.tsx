import { useMutation, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";
import { api, keys, type PairingRequest } from "@/api";
import { Field } from "@/components/field";
import { FormActions } from "@/components/form-actions";
import { useNotify } from "@/components/notices";
import { FormError } from "@/components/states";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { useT } from "@/i18n";
import { CAPABILITY_ICON } from "@/lib/icons";

const CODE = /^\d{6}$/;

/** What the person typed, as the code: spaces and dashes people add while reading are ignored. */
function normaliseCode(typed: string): string {
  return typed.replace(/[\s-]/g, "");
}

/**
 * Approving needs the code the device shows: it proves the person approving can see the device.
 * The code is never displayed here. What to withhold from the satellite is decided now.
 */
export function ApproveForm({
  request,
  onDone,
  additionId,
  alreadyWithheld = [],
}: {
  request: PairingRequest;
  onDone?: () => void;
  /** the addition this approval completes: its name, room and what it withholds apply */
  additionId?: string;
  /** what the addition withholds: decided there, not here */
  alreadyWithheld?: string[];
}) {
  const t = useT();
  const queryClient = useQueryClient();
  const notify = useNotify();
  const [code, setCode] = useState("");
  const [invalid, setInvalid] = useState<string | null>(null);
  const [withheld, setWithheld] = useState<ReadonlySet<string>>(new Set());
  const approve = useMutation({
    mutationFn: () =>
      api.approve(request.pairing_id, {
        code: normaliseCode(code),
        withheld: [...withheld].sort(),
        ...(additionId ? { addition_id: additionId } : {}),
      }),
    onSuccess: (satellite) => {
      void queryClient.invalidateQueries({ queryKey: keys.satellites });
      notify(t("sat-paired-notice", { id: satellite.id, room: satellite.room }));
      onDone?.();
    },
  });

  function submit(event: FormEvent) {
    event.preventDefault();
    if (!CODE.test(normaliseCode(code))) {
      setInvalid(t("sat-code-invalid"));
      return;
    }
    setInvalid(null);
    approve.mutate();
  }

  const codeId = `code-${request.pairing_id}`;
  return (
    <form onSubmit={submit} className="grid gap-5" noValidate>
      <div className="rounded-md bg-paper-sunken px-5 py-5">
        <Field label={t("sat-code-label")} htmlFor={codeId} error={invalid}>
          <Input
            id={codeId}
            inputMode="numeric"
            autoComplete="one-time-code"
            maxLength={9}
            placeholder="000 000"
            aria-invalid={invalid ? true : undefined}
            aria-describedby={invalid ? `${codeId}-error` : undefined}
            className="h-12 w-48 bg-paper-raised font-mono text-2xl tracking-[0.35em]"
            spellCheck={false}
            value={code}
            onChange={(e) => setCode(e.target.value)}
          />
        </Field>
      </div>
      <fieldset>
        <legend className="mb-1 text-meta font-medium">{t("sat-grant-legend")}</legend>
        <p className="mb-2 text-micro text-ink-muted">{t("sat-grant-hint")}</p>
        {request.capabilities.length === 0 ? (
          <p className="text-meta text-ink-muted">{t("sat-grant-none")}</p>
        ) : (
          <ul className="grid gap-2 sm:grid-cols-2">
            {request.capabilities.map((c) => {
              const id = `${request.pairing_id}-${c.name}`;
              const decided = alreadyWithheld.includes(c.name);
              return (
                <li key={c.name}>
                  <label htmlFor={id} className="flex items-start gap-2.5">
                    <Checkbox
                      id={id}
                      checked={!decided && !withheld.has(c.name)}
                      disabled={decided}
                      onCheckedChange={(on) =>
                        setWithheld((current) => {
                          const next = new Set(current);
                          if (on) next.delete(c.name);
                          else next.add(c.name);
                          return next;
                        })
                      }
                      className="mt-0.5"
                    />
                    <span className="flex items-start gap-2 text-meta">
                      {(() => {
                        const Icon = CAPABILITY_ICON[c.name];
                        return Icon ? <Icon className="mt-0.5 size-3.5 text-ink-muted" aria-hidden="true" /> : null;
                      })()}
                      <span>
                        {c.label} <code className="block text-micro text-ink-faint">{c.name}</code>
                      </span>
                    </span>
                  </label>
                </li>
              );
            })}
          </ul>
        )}
      </fieldset>
      <FormError error={approve.error} />
      <FormActions>
        <Button type="submit" disabled={approve.isPending}>
          {approve.isPending ? t("sat-pairing") : t("sat-pair")}
        </Button>
      </FormActions>
    </form>
  );
}
