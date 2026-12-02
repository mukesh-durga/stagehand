import { clsx, type ClassValue } from "clsx";
import { extendTailwindMerge } from "tailwind-merge";

// The design system adds font sizes (2xs, md) and elevation shadows (e1-e3);
// tailwind-merge must know them, or `text-md` is mistaken for a text color and
// dropped when merged with `text-foreground`.
const twMerge = extendTailwindMerge({
  extend: {
    classGroups: {
      "font-size": [{ text: ["2xs", "md"] }],
      shadow: [{ shadow: ["e1", "e2", "e3", "glow", "glow-cyan", "focus"] }],
    },
  },
});

/** Merge Tailwind class names, resolving conflicts. */
export function cn(...inputs: ClassValue[]): string {
  return twMerge(clsx(inputs));
}
