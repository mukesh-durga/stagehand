import { useEffect, useRef, useState } from "react";

/**
 * Scroll-triggered reveal. Attach `ref` and spread `props` on an element:
 * it fades up the first time it enters the viewport (styles in index.css,
 * `[data-reveal]`). Content is visible by default: it is only hidden once we
 * know an IntersectionObserver exists and the element starts off-screen, and
 * reduced motion shows it at once.
 */
export function useReveal<T extends HTMLElement>(delayMs = 0) {
  const ref = useRef<T>(null);
  const [state, setState] = useState<"idle" | "pending" | "done">("idle");

  useEffect(() => {
    const el = ref.current;
    if (!el || typeof IntersectionObserver === "undefined") return;
    if (el.getBoundingClientRect().top < window.innerHeight * 0.92) {
      setState("done");
      return;
    }
    setState("pending");
    const io = new IntersectionObserver(
      ([entry]) => {
        if (entry.isIntersecting) {
          setState("done");
          io.disconnect();
        }
      },
      { rootMargin: "0px 0px -8% 0px", threshold: 0.08 },
    );
    io.observe(el);
    return () => io.disconnect();
  }, []);

  return {
    ref,
    /** True once the element has been seen (drives in-view animations). */
    seen: state === "done",
    props: {
      "data-reveal": state,
      style: delayMs ? ({ ["--reveal-delay" as string]: `${delayMs}ms` }) : undefined,
    },
  };
}

/** True while the element is on screen: pause work that nobody can see. */
export function useOnScreen<T extends Element>(threshold = 0.15) {
  const ref = useRef<T>(null);
  const [visible, setVisible] = useState(true);
  useEffect(() => {
    const el = ref.current;
    if (!el || typeof IntersectionObserver === "undefined") return;
    const io = new IntersectionObserver(([e]) => setVisible(e.isIntersecting), { threshold });
    io.observe(el);
    return () => io.disconnect();
  }, [threshold]);
  return { ref, visible };
}
