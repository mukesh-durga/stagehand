import { cn } from "@/lib/utils";

export function Kbd({ children, className }: { children: React.ReactNode; className?: string }) {
  return (
    <kbd className={cn("inline-flex h-5 min-w-5 items-center justify-center rounded border border-border-strong bg-surface-raised px-1 font-mono text-2xs text-muted-foreground shadow-[inset_0_-1px_0_hsl(var(--border-strong))]", className)}>
      {children}
    </kbd>
  );
}
