/**
 * The agent's sheet, opened from its name at the top of the thread, as a contact's card: who it is, then what it is
 * doing for the person right now (their tasks under way, the alerts that will ring for them), each leading to its
 * page or cancelled from here, without leaving the thread.
 */
import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ArrowUpRight, Workflow } from "lucide-react";
import { type Alert, alertsQuery, type Task, tasksQuery } from "@/api";
import { AgentFigure } from "@/components/agent-figure";
import { CardHead } from "@/components/card";
import { IconTile } from "@/components/marks";
import { SheetPanel, SideSheet } from "@/components/overlay-form";
import { RowList, Section } from "@/components/page";
import { Empty } from "@/components/states";
import { AlertMark, CancelAlert, rings } from "@/features/alerts/parts";
import { TaskLine } from "@/features/tasks/parts";
import { useT } from "@/i18n";
import { useCan, useMe } from "@/lib/session";

/** What is for this person: theirs, or the household's (no one's in particular). */
const forMe = (owner: { id: string } | null, me: string | null) => owner === null || owner.id === me;

export function AgentSheet({ open, onOpenChange }: { open: boolean; onOpenChange: (open: boolean) => void }) {
  const t = useT();
  const me = useMe();
  const person = me.account.person?.id ?? null;
  const canTasks = useCan("tasks:read");
  const canAlerts = useCan("alerts:read");
  const tasks = useQuery({ ...tasksQuery, enabled: open && canTasks });
  const alerts = useQuery({ ...alertsQuery, enabled: open && canAlerts });
  const running = (tasks.data?.tasks ?? []).filter(
    (task) => (task.state === "working" || task.state === "waiting") && forMe(task.owner, person),
  );
  const coming = (alerts.data?.alerts ?? []).filter((alert) => forMe(alert.owner, person));
  const nothing = !running.length && !coming.length && (tasks.isSuccess || alerts.isSuccess);

  return (
    <SideSheet open={open} onOpenChange={onOpenChange}>
      <SheetPanel
        mark={<AgentFigure state="idle" size="sm" />}
        kind={t("chat-agent-kind")}
        title={me.assistant}
        description={t("chat-agent-about", { assistant: me.assistant })}
      >
        <div className="grid gap-8 pt-2">
          {canTasks && running.length ? (
            <Section title={t("chat-agent-doing")} count={running.length} level={3}>
              <RowList>
                {running.map((task) => (
                  <TaskRow key={task.id} task={task} />
                ))}
              </RowList>
            </Section>
          ) : null}
          {canAlerts && coming.length ? (
            <Section title={t("chat-agent-coming")} count={coming.length} level={3}>
              <RowList>
                {coming.map((alert) => (
                  <AlertRow key={alert.id} alert={alert} />
                ))}
              </RowList>
            </Section>
          ) : null}
          {nothing ? <Empty>{t("chat-agent-nothing", { assistant: me.assistant })}</Empty> : null}
        </div>
      </SheetPanel>
    </SideSheet>
  );
}

function TaskRow({ task }: { task: Task }) {
  return (
    <li>
      <Link
        to="/tasks/$taskId"
        params={{ taskId: task.id }}
        className="group flex items-center gap-3 px-4 py-3 transition-colors hover:bg-paper-sunken"
      >
        <CardHead
          className="flex-1"
          mark={<IconTile icon={Workflow} tone="task" size="sm" />}
          title={task.title}
          line={<TaskLine task={task} state className="text-meta" />}
        />
        <ArrowUpRight className="size-4 shrink-0 text-ink-faint group-hover:text-ink" aria-hidden="true" />
      </Link>
    </li>
  );
}

function AlertRow({ alert }: { alert: Alert }) {
  return (
    <li className="flex items-center gap-1 pr-2">
      <Link
        to="/alerts/$alertId"
        params={{ alertId: alert.id }}
        className="min-w-0 flex-1 px-4 py-3 transition-colors hover:bg-paper-sunken"
      >
        <CardHead mark={<AlertMark alert={alert} size="sm" />} title={alert.title} line={rings(alert)} />
      </Link>
      <CancelAlert alert={alert} compact />
    </li>
  );
}
