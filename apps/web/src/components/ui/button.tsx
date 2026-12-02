import { forwardRef, type ButtonHTMLAttributes } from "react";

import { Spinner } from "@/components/ui/loading";
import { cn } from "@/lib/utils";

type Variant = "default" | "primary" | "secondary" | "outline" | "ghost" | "danger" | "link";
type Size = "xs" | "sm" | "md" | "lg" | "icon" | "icon-sm";

export interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: Variant;
  size?: Size;
  /** Shows a spinner, keeps the width, and disables the button. */
  loading?: boolean;
}

const variants: Record<Variant, string> = {
  default:
    "bg-primary text-primary-foreground shadow-e1 hover:bg-primary/90 active:bg-primary/80 " +
    "bg-[linear-gradient(180deg,hsl(0_0%_100%/0.12),transparent)]",
  primary:
    "bg-primary text-primary-foreground shadow-e1 hover:bg-primary/90 active:bg-primary/80 " +
    "bg-[linear-gradient(180deg,hsl(0_0%_100%/0.12),transparent)]",
  secondary: "bg-surface-raised text-foreground border border-border hover:bg-surface-overlay hover:border-border-strong",
  outline: "border border-border bg-transparent text-foreground hover:bg-surface-raised hover:border-border-strong",
  ghost: "bg-transparent text-muted-foreground hover:bg-surface-raised hover:text-foreground",
  danger: "bg-destructive/12 text-destructive border border-destructive/30 hover:bg-destructive/20",
  link: "bg-transparent text-accent-foreground underline-offset-4 hover:underline px-0 h-auto",
};

const sizes: Record<Size, string> = {
  xs: "h-7 px-2.5 text-xs gap-1.5",
  sm: "h-8 px-3 text-sm gap-1.5",
  md: "h-9 px-3.5 text-sm gap-2",
  lg: "h-11 px-5 text-md gap-2",
  icon: "h-9 w-9",
  "icon-sm": "h-7 w-7",
};

export const Button = forwardRef<HTMLButtonElement, ButtonProps>(
  ({ className, variant = "default", size = "md", loading = false, disabled, children, ...props }, ref) => (
    <button
      ref={ref}
      disabled={disabled || loading}
      aria-busy={loading || undefined}
      className={cn(
        "relative inline-flex select-none items-center justify-center whitespace-nowrap rounded-md font-medium",
        "transition-[background-color,border-color,color,box-shadow,transform] duration-fast ease-out",
        "active:translate-y-px focus-visible:outline-none focus-visible:shadow-focus",
        "disabled:pointer-events-none disabled:opacity-50",
        "[&_svg]:size-4 [&_svg]:shrink-0",
        variants[variant],
        sizes[size],
        className,
      )}
      {...props}
    >
      {loading && <Spinner className="absolute" />}
      <span className={cn("inline-flex items-center gap-[inherit]", loading && "invisible")}>{children}</span>
    </button>
  ),
);
Button.displayName = "Button";
