import type { ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";

/**
 * Confirmation for an action that cannot be undone. Built on Dialog: focus is
 * trapped, Escape and the backdrop cancel, and focus returns to the control
 * that opened it. Focus starts on a control that cancels, so Enter on open
 * never confirms by accident.
 */
export function ConfirmDialog({
  open, onClose, onConfirm, title, description, confirmLabel = "Delete", tone = "danger", busy = false, children,
}: {
  open: boolean;
  onClose: () => void;
  onConfirm: () => void;
  title: string;
  /** What happens, and what cannot be recovered. */
  description: string;
  confirmLabel?: string;
  tone?: "danger" | "default";
  busy?: boolean;
  /** Optional detail, such as the item being removed. */
  children?: ReactNode;
}) {
  return (
    <Dialog
      open={open}
      onClose={onClose}
      title={title}
      description={description}
      className="max-w-md"
      footer={
        <>
          <Button size="sm" variant="ghost" onClick={onClose} disabled={busy}>Cancel</Button>
          <Button size="sm" variant={tone === "danger" ? "danger" : "default"} onClick={onConfirm} loading={busy} disabled={busy}>
            {confirmLabel}
          </Button>
        </>
      }
    >
      {children}
    </Dialog>
  );
}
