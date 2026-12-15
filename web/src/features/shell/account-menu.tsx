import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { Bell, Languages, LogOut, Monitor, Moon, Sun } from "lucide-react";
import { useState } from "react";
import { api, keys, setCsrfToken } from "@/api";
import { Avatar } from "@/components/marks";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { NotificationsDialog } from "@/features/notifications/notifications-dialog";
import { isLocale, type Locale, useLocale, useT } from "@/i18n";
import { roleLabel } from "@/lib/labels";
import { useMe } from "@/lib/session";
import { type ThemeChoice, useTheme } from "@/lib/theme";

/** Language names in their own language: whoever does not read the current one finds theirs. */
const LANGUAGES: { value: Locale; name: string }[] = [
  { value: "en", name: "English" },
  { value: "fr", name: "Français" },
];

/** `compact`: the mark alone (a phone's top bar); `"narrow"`: the mark alone until `lg`, then the name beside it
 * (the rail). */
export function AccountMenu({ compact = false }: { compact?: boolean | "narrow" }) {
  const t = useT();
  const me = useMe();
  const { choice, choose } = useTheme();
  const { locale, setLocale } = useLocale();
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const [notifications, setNotifications] = useState(false);
  const logout = useMutation({
    mutationFn: api.logout,
    onSettled: () => {
      setCsrfToken(null);
      queryClient.clear();
      void navigate({ to: "/login" });
    },
  });
  const language = useMutation({
    mutationFn: (next: Locale) => api.setLocale(next),
    onMutate: (next) => setLocale(next),
    onSuccess: (updated) => {
      queryClient.setQueryData(keys.me, updated);
      // server-rendered texts (journal, reasons, connectors) come back in the new language
      void queryClient.invalidateQueries({ predicate: (q) => q.queryKey[0] !== "me" });
    },
  });

  return (
    <>
      <DropdownMenu>
        <DropdownMenuTrigger
          className={
            compact === true
              ? "grid size-11 place-items-center rounded-xl hover:bg-paper-sunken data-popup-open:bg-paper-sunken"
              : "flex w-full items-center gap-2.5 rounded-lg p-1.5 text-left hover:bg-ink/6 data-popup-open:bg-ink/6 narrow:justify-center"
          }
        >
          <Avatar name={me.account.person?.name ?? me.account.login} size="lg" />
          {compact === true ? null : (
            <span className="min-w-0 flex-1 narrow:hidden">
              <span className="block truncate text-body font-medium text-ink">
                {me.account.person?.name ?? me.account.login}
              </span>
              <span className="block truncate text-meta text-ink-muted">{roleLabel(me.account.role)}</span>
            </span>
          )}
          <span className="sr-only">{t("shell-account-menu")}</span>
        </DropdownMenuTrigger>
        <DropdownMenuContent
          side={compact === true ? "bottom" : "top"}
          align={compact === true ? "end" : "start"}
          className="w-60 border border-rule bg-paper-raised"
        >
          <DropdownMenuGroup>
            <DropdownMenuLabel className="font-mono text-micro font-normal">{me.account.login}</DropdownMenuLabel>
          </DropdownMenuGroup>
          <DropdownMenuSeparator />
          <DropdownMenuGroup>
            <DropdownMenuLabel className="caption">{t("shell-theme")}</DropdownMenuLabel>
            <DropdownMenuRadioGroup value={choice} onValueChange={(value) => choose(value as ThemeChoice)}>
              <DropdownMenuRadioItem value="system">
                <Monitor /> {t("shell-theme-system")}
              </DropdownMenuRadioItem>
              <DropdownMenuRadioItem value="light">
                <Sun /> {t("shell-theme-light")}
              </DropdownMenuRadioItem>
              <DropdownMenuRadioItem value="dark">
                <Moon /> {t("shell-theme-dark")}
              </DropdownMenuRadioItem>
            </DropdownMenuRadioGroup>
          </DropdownMenuGroup>
          <DropdownMenuSeparator />
          <DropdownMenuGroup>
            <DropdownMenuLabel className="caption flex items-center gap-1.5">
              <Languages className="size-3" aria-hidden="true" /> {t("shell-language")}
            </DropdownMenuLabel>
            <DropdownMenuRadioGroup value={locale} onValueChange={(value) => isLocale(value) && language.mutate(value)}>
              {LANGUAGES.map((l) => (
                <DropdownMenuRadioItem key={l.value} value={l.value} lang={l.value}>
                  {l.name}
                </DropdownMenuRadioItem>
              ))}
            </DropdownMenuRadioGroup>
          </DropdownMenuGroup>
          <DropdownMenuSeparator />
          <DropdownMenuItem onClick={() => setNotifications(true)}>
            <Bell /> {t("notifications-open")}
          </DropdownMenuItem>
          <DropdownMenuItem onClick={() => logout.mutate()}>
            <LogOut /> {t("shell-sign-out")}
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
      <NotificationsDialog open={notifications} onOpenChange={setNotifications} />
    </>
  );
}
