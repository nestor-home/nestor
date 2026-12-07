import { useMutation, useQueryClient } from "@tanstack/react-query";
import { BellOff } from "lucide-react";
import { api, type DoNotDisturb, keys } from "@/api";
import { CardHead } from "@/components/card";
import { IconTile } from "@/components/marks";
import { useNotify } from "@/components/notices";
import { FormError } from "@/components/states";
import { Button } from "@/components/ui/button";
import { useT } from "@/i18n";
import { moment } from "@/lib/dates";
import { useMe } from "@/lib/session";

/** Where the agent was asked to be quiet, until when; whoever asked for it, or manages every alert, lifts it here. */
export function DoNotDisturbRow({ quiet }: { quiet: DoNotDisturb }) {
  const t = useT();
  const me = useMe();
  const queryClient = useQueryClient();
  const notify = useNotify();
  const lift = useMutation({
    mutationFn: () => api.endDoNotDisturb(quiet.id),
    onSuccess: () => notify(t("home-dnd-lifted", { assistant: me.assistant })),
    onSettled: () => queryClient.invalidateQueries({ queryKey: keys.initiative }),
  });
  const where = quiet.rooms.length ? quiet.rooms.join(", ") : t("home-dnd-home");
  return (
    <li className="surface p-3.5">
      <CardHead
        mark={<IconTile icon={BellOff} tone="ink" size="sm" />}
        title={t("home-dnd", { where })}
        line={t("home-dnd-until", { until: moment(quiet.until), assistant: me.assistant })}
        aside={
          quiet.liftable ? (
            <Button variant="outline" size="sm" disabled={lift.isPending} onClick={() => lift.mutate()}>
              {t("home-dnd-lift")}
            </Button>
          ) : null
        }
      />
      <FormError error={lift.error} />
    </li>
  );
}
