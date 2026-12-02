import { forwardRef, type InputHTMLAttributes } from "react";

import { cn } from "@/lib/utils";

export const fieldClass = cn(
  "w-full rounded-md border border-input bg-surface-sunken px-3 text-sm text-foreground shadow-[inset_0_1px_2px_hsl(240_10%_2%/0.4)]",
  "placeholder:text-subtle transition-[border-color,box-shadow] duration-fast ease-out",
  "hover:border-border-strong focus-visible:border-violet/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-violet/25",
  "disabled:cursor-not-allowed disabled:opacity-50 aria-[invalid=true]:border-destructive/60 aria-[invalid=true]:ring-destructive/20",
);

export const Input = forwardRef<HTMLInputElement, InputHTMLAttributes<HTMLInputElement>>(
  ({ className, ...props }, ref) => <input ref={ref} className={cn(fieldClass, "h-9", className)} {...props} />,
);
Input.displayName = "Input";
