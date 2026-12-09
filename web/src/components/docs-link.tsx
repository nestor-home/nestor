import { ExternalLink } from "lucide-react";
import type { ReactNode } from "react";
import { buttonVariants } from "@/components/ui/button";
import { useLocale } from "@/i18n";
import { docsUrl } from "@/lib/docs";

/** A page of Nestor's documentation (`docsUrl`), opened in a new tab, in the reader's language. */
export function DocsLink({
  page,
  size,
  className,
  children,
}: {
  page: string;
  size?: "sm";
  className?: string;
  children: ReactNode;
}) {
  const { locale } = useLocale();
  return (
    <a
      href={docsUrl(page, locale)}
      target="_blank"
      rel="noreferrer"
      className={buttonVariants({ variant: "ghost", size, className })}
    >
      {children}
      <ExternalLink aria-hidden="true" />
    </a>
  );
}
