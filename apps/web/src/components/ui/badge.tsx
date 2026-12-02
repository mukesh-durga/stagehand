import type { HTMLAttributes } from "react";

import { cn } from "@/lib/utils";

export type BadgeVariant = "default" | "success" | "destructive" | "warning" | "info" | "muted" | "violet" | "cyan" | "outline";

interface BadgeProps extends HTMLAttributes<HTMLSpanElement> {
  variant?: BadgeVariant;
}

const variants: Record<BadgeVariant, string> = {
  default: "bg-primary/15 text-accent-foreground ring-primary/25",
  violet: "bg-violet/12 text-accent-foreground ring-violet/25",
  cyan: "bg-cyan/10 text-cyan ring-cyan/25",
  success: "bg-success/12 text-success ring-success/25",
  destructive: "bg-destructive/12 text-destructive ring-destructive/25",
  warning: "bg-warning/12 text-warning ring-warning/25",
  info: "bg-info/12 text-info ring-info/25",
  muted: "bg-surface-raised text-muted-foreground ring-border",
  outline: "bg-transparent text-muted-foreground ring-border-strong",
};

export function Badge({ className, variant = "default", ...props }: BadgeProps) {
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1.5 whitespace-nowrap rounded-full px-2 py-0.5 text-xs font-medium ring-1 ring-inset",
        variants[variant],
        className,
      )}
      {...props}
    />
  );
}
