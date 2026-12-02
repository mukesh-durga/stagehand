import { forwardRef, type TextareaHTMLAttributes } from "react";

import { fieldClass } from "@/components/ui/input";
import { cn } from "@/lib/utils";

export const Textarea = forwardRef<HTMLTextAreaElement, TextareaHTMLAttributes<HTMLTextAreaElement>>(
  ({ className, ...props }, ref) => (
    <textarea ref={ref} className={cn(fieldClass, "min-h-[76px] py-2 leading-relaxed", className)} {...props} />
  ),
);
Textarea.displayName = "Textarea";
