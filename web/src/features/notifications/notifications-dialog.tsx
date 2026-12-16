import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Bell, BellOff, Smartphone } from "lucide-react";
import { useEffect, useState } from "react";
import { api, keys, type PushDevice, pushDevicesQuery, pushQuery } from "@/api";
import { Ago } from "@/components/ago";
import { IconTile } from "@/components/marks";
import { FormDialog } from "@/components/overlay-form";
import { RowList } from "@/components/page";
import { Failure, Loading, Notice } from "@/components/states";
import { Status } from "@/components/status";
import { Button } from "@/components/ui/button";
import { useT } from "@/i18n";
import { blocked, browserName, endpoint, subscribe, unsubscribe } from "@/lib/push";

/**
 * Notifications on the person's devices: turning them on for the browser in hand (the browser asks for permission on
 * that click, never before), the devices that take them, each turned off in one click. When this browser or the
 * instance cannot take them, it says why and what to do.
 */
export function NotificationsDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (open: boolean) => void }) {
  const t = useT();
  return (
    <FormDialog
      open={open}
      onOpenChange={onOpenChange}
      title={t("notifications-title")}
      description={t("notifications-description")}
    >
      {() => <Notifications />}
    </FormDialog>
  );
}

function Notifications() {
  const t = useT();
  const queryClient = useQueryClient();
  const push = useQuery(pushQuery);
  const devices = useQuery(pushDevicesQuery);
  // the address this browser takes notifications at: `undefined` until read
  const [here, setHere] = useState<string | null | undefined>(undefined);
  const [refused, setRefused] = useState(false);
  useEffect(() => {
    let live = true;
    void endpoint().then((found) => live && setHere(found));
    return () => {
      live = false;
    };
  }, []);
  const refresh = () => queryClient.invalidateQueries({ queryKey: keys.pushDevices });

  const turnOn = useMutation({
    mutationFn: async (publicKey: string) => {
      const made = await subscribe(publicKey);
      if (made === "denied") return null;
      const { endpoint: address, keys: secrets } = made;
      if (!address || !secrets?.p256dh || !secrets.auth) throw new Error("subscription without keys");
      await api.addPushDevice({
        endpoint: address,
        keys: { p256dh: secrets.p256dh, auth: secrets.auth },
        label: browserName(),
      });
      return address;
    },
    onSuccess: (address) => {
      setRefused(address === null);
      if (address) setHere(address);
      void refresh();
    },
  });
  const remove = useMutation({
    mutationFn: async (device: PushDevice) => {
      await api.removePushDevice(device.id);
      if (device.endpoint === here) await unsubscribe();
      return device;
    },
    onSuccess: (device) => {
      if (device.endpoint === here) setHere(null);
      void refresh();
    },
  });

  if (push.isError) return <Failure error={push.error} retry={() => void push.refetch()} />;
  if (!push.data || here === undefined) return <Loading lines={2} />;
  const { public_key: publicKey, unavailable } = push.data;
  if (unavailable || !publicKey)
    return <Notice tone="attention">{t("notifications-unavailable", { why: unavailable ?? "no_secret_key" })}</Notice>;
  const why = blocked();
  const mine = devices.data?.find((d) => d.endpoint === here);

  return (
    <div className="grid gap-6">
      {why ? (
        <Notice tone="attention">{t("notifications-blocked", { why })}</Notice>
      ) : mine ? (
        <div className="flex flex-wrap items-center justify-between gap-3">
          <Status tone="ok">{t("notifications-on-here")}</Status>
          <Button variant="outline" size="sm" disabled={remove.isPending} onClick={() => remove.mutate(mine)}>
            <BellOff /> {t("notifications-turn-off")}
          </Button>
        </div>
      ) : (
        <div className="grid gap-3">
          <Button
            variant="accent"
            className="justify-self-start"
            disabled={turnOn.isPending}
            onClick={() => turnOn.mutate(publicKey)}
          >
            <Bell /> {t("notifications-turn-on")}
          </Button>
          {refused ? <Notice tone="attention">{t("notifications-refused")}</Notice> : null}
        </div>
      )}
      {turnOn.isError ? <Failure error={turnOn.error} /> : null}
      {remove.isError ? <Failure error={remove.error} /> : null}

      <section className="grid gap-3" aria-labelledby="notifications-devices">
        <h3 id="notifications-devices" className="text-body font-medium text-ink">
          {t("notifications-devices")}
        </h3>
        {devices.isError ? (
          <Failure error={devices.error} retry={() => void devices.refetch()} />
        ) : !devices.data ? (
          <Loading lines={1} />
        ) : devices.data.length === 0 ? (
          <p className="text-body text-ink-muted">{t("notifications-none")}</p>
        ) : (
          <RowList aria-label={t("notifications-devices")}>
            {devices.data.map((device) => (
              <DeviceRow
                key={device.id}
                device={device}
                here={device.endpoint === here}
                busy={remove.isPending}
                onRemove={() => remove.mutate(device)}
              />
            ))}
          </RowList>
        )}
      </section>
    </div>
  );
}

function DeviceRow({
  device,
  here,
  busy,
  onRemove,
}: {
  device: PushDevice;
  here: boolean;
  busy: boolean;
  onRemove: () => void;
}) {
  const t = useT();
  const name = device.label || t("notifications-device-unnamed");
  return (
    <li className="flex items-center gap-3 px-4 py-3">
      <IconTile icon={Smartphone} size="sm" />
      <div className="min-w-0 flex-1">
        <p className="font-medium text-ink">
          {name}
          {here ? (
            <span className="ml-2 text-meta font-normal text-ember">{t("notifications-this-device")}</span>
          ) : null}
        </p>
        <p className="text-meta text-ink-muted">
          {t("notifications-added")} <Ago iso={device.created_at} />
          {device.last_success_at ? (
            <>
              {" · "}
              {t("notifications-last")} <Ago iso={device.last_success_at} />
            </>
          ) : null}
        </p>
      </div>
      <Button
        variant="ghost"
        size="sm"
        disabled={busy}
        onClick={onRemove}
        aria-label={t("notifications-remove-label", { device: name })}
      >
        {t("notifications-remove")}
      </Button>
    </li>
  );
}
