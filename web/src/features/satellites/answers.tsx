import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api, keys, type Satellite } from "@/api";
import { useNotify } from "@/components/notices";
import { Section } from "@/components/page";
import { FormError } from "@/components/states";
import { Switch } from "@/components/ui/switch";
import { useT } from "@/i18n";
import { deviceName } from "@/lib/labels";
import { useCan, useMe } from "@/lib/session";

/** Whether the assistant listens on the satellite for the answer to a question it asked there on its own. */
export function AnswersSection({ satellite: s }: { satellite: Satellite }) {
  const t = useT();
  const me = useMe();
  const manages = useCan("satellites:write");
  const queryClient = useQueryClient();
  const notify = useNotify();
  const save = useMutation({
    mutationFn: (awaits: boolean) => api.setAnswers(s.id, awaits),
    onSuccess: (saved) => {
      void queryClient.invalidateQueries({ queryKey: keys.satellites });
      const said = saved.awaits_answers ? "sat-answers-on" : "sat-answers-off";
      notify(t(said, { assistant: me.assistant, name: deviceName(s) }));
    },
  });
  if (!manages || !s.calls) return null;
  return (
    <Section title={t("sat-answers-title")}>
      <div className="surface grid gap-3 p-5">
        <label htmlFor={`${s.id}-answers`} className="flex items-start justify-between gap-4">
          <span>
            <span className="block text-meta text-ink">{t("sat-answers-switch", { assistant: me.assistant })}</span>
            <span className="block max-w-xl text-micro text-ink-muted">{t("sat-answers-hint")}</span>
          </span>
          <Switch
            id={`${s.id}-answers`}
            checked={save.isPending ? (save.variables ?? s.awaits_answers) : s.awaits_answers}
            disabled={save.isPending}
            onCheckedChange={(on) => save.mutate(on)}
          />
        </label>
        <FormError error={save.error} />
      </div>
    </Section>
  );
}
