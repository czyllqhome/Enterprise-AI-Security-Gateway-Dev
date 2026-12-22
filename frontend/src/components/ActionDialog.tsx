import { type ReactNode, useEffect, useId, useRef } from "react";
import { X } from "lucide-react";

type ActionDialogProps = {
  title: string;
  confirm: string;
  busy: boolean;
  danger?: boolean;
  secondary?: ReactNode;
  cancel?: string;
  error?: string;
  onClose: () => void;
  onConfirm: (form: FormData) => void;
  children: ReactNode;
};

export function ActionDialog({ title, confirm, busy, danger, error, onClose, onConfirm, children, secondary, cancel = "取消" }: ActionDialogProps) {
  const ref = useRef<HTMLDialogElement>(null);
  const heading = useId();

  useEffect(() => {
    const dialog = ref.current!;
    if (typeof dialog.showModal === "function") dialog.showModal();
    else dialog.open = true;
    return () => dialog.close?.();
  }, []);

  return (
    <dialog
      ref={ref}
      className="action-dialog"
      aria-labelledby={heading}
      onCancel={(event) => {
        event.preventDefault();
        if (!busy) onClose();
      }}
    >
      <form onSubmit={(event) => {
        event.preventDefault();
        if (!busy) onConfirm(new FormData(event.currentTarget));
      }}>
        <header>
          <h2 id={heading}>{title}</h2>
          <button className="icon-btn" type="button" aria-label="关闭对话框" disabled={busy} onClick={onClose}><X size={18} /></button>
        </header>
        <div className="form-stack">
          {children}
          {error && <p role="alert">{error}</p>}
        </div>
        <footer>
          <button className="secondary-btn" type="button" disabled={busy} onClick={onClose}>{cancel}</button>
          {secondary}
          <button className={danger ? "primary-btn destructive" : "primary-btn"} disabled={busy}>{confirm}</button>
        </footer>
      </form>
    </dialog>
  );
}
