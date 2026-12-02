import type { HTMLAttributes } from "react";

import { cn } from "@/lib/utils";

type CardVariant = "default" | "raised" | "accent" | "ghost";

const variants: Record<CardVariant, string> = {
  default: "border border-border bg-surface shadow-e1",
  raised: "border border-border bg-surface-raised shadow-e2",
  accent: "gradient-border shadow-e2",
  ghost: "border border-dashed border-border bg-transparent",
};

export function Card({ className, variant = "default", ...props }: HTMLAttributes<HTMLDivElement> & { variant?: CardVariant }) {
  return <div className={cn("rounded-xl text-card-foreground", variants[variant], className)} {...props} />;
}

export function CardHeader({ className, ...props }: HTMLAttributes<HTMLDivElement>) {
  return <div className={cn("flex flex-col gap-1 p-5", className)} {...props} />;
}

export function CardTitle({ className, ...props }: HTMLAttributes<HTMLHeadingElement>) {
  return <h3 className={cn("text-sm font-medium text-muted-foreground", className)} {...props} />;
}

export function CardDescription({ className, ...props }: HTMLAttributes<HTMLParagraphElement>) {
  return <p className={cn("text-sm text-subtle", className)} {...props} />;
}

export function CardContent({ className, ...props }: HTMLAttributes<HTMLDivElement>) {
  return <div className={cn("p-5 pt-0", className)} {...props} />;
}

export function CardFooter({ className, ...props }: HTMLAttributes<HTMLDivElement>) {
  return <div className={cn("flex items-center gap-2 border-t border-border px-5 py-3", className)} {...props} />;
}
