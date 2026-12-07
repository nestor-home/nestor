import { useMutation, useQueryClient } from "@tanstack/react-query";
import { BellOff } from "lucide-react";
import { api, type DoNotDisturb, keys } from "@/api";
import { CardHead } from "@/components/card";
import { IconTile } from "@/components/marks";
import { useNotify } from "@/components/notices";
import { Button } from "@/components/ui/button";
import { useT } from "@/i18n";
import { hourMinute } from "@/lib/dates";
import { useCan, useMe } from "@/lib/session";

/** Where the agent was asked to be quiet, until when; whoever may talk to it lifts it. */
export function DoNotDisturbRow({ quiet }: { quiet: DoNotDisturb }) {
  const t = useT();
  const me = useMe();
  const lifts = useCan("chat:write");
  const queryClient = useQueryClient();
  const notify = useNotify();
  const lift = useMutation({
    mutationFn: () => api.endDoNotDisturb(quiet.id),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: keys.initiative });
      notify(t("home-dnd-lifted", { assistant: me.assistant }));
    },
  });
  const where = quiet.rooms.length ? quiet.rooms.join(", ") : t("home-dnd-home");
  return (
    <li className="surface p-3.5">
      <CardHead
        mark={<IconTile icon={BellOff} tone="ink" size="sm" />}
        title={t("home-dnd", { where })}
        line={t("home-dnd-until", { until: hourMinute(quiet.until), assistant: me.assistant })}
        aside={
          lifts ? (
            <Button variant="outline" size="sm" disabled={lift.isPending} onClick={() => lift.mutate()}>
              {t("home-dnd-lift")}
            </Button>
          ) : null
        }
      />
    </li>
  );
}
