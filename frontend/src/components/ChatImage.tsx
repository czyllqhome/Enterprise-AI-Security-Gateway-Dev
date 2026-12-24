import { ImageOff, LoaderCircle, Maximize2, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { fetchChatImage } from "../api/client";

// Unsent files live only in the draft. Saved images use a protected API path.
type ImageSource = Blob | string;

function useImageUrl(source: ImageSource | null) {
  const [image, setImage] = useState<{ source: ImageSource; url: string | null }>();
  useEffect(() => {
    if (!source) return;
    const controller = new AbortController();
    let url: string | undefined;
    async function load(input: ImageSource) {
      try {
        const blob = typeof input === "string" ? await fetchChatImage(input, controller.signal) : input;
        if (controller.signal.aborted) return;
        url = URL.createObjectURL(blob);
        setImage({ source: input, url });
      } catch {
        if (!controller.signal.aborted) setImage({ source: input, url: null });
      }
    }
    void load(source);
    return () => {
      controller.abort();
      if (url) URL.revokeObjectURL(url);
    };
  }, [source]);
  return image?.source === source ? image.url : undefined;
}

type ImageProps = { filename: string; source: ImageSource };

function ImageViewer({ filename, source, thumbnail, onClose }: ImageProps & {
  thumbnail: string;
  onClose: () => void;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const full = useImageUrl(typeof source === "string" ? source + "?full=true" : null);
  const [decodeError, setDecodeError] = useState(false);
  const failed = full === null || decodeError;
  useEffect(() => {
    const dialog = ref.current!;
    if (dialog.showModal) dialog.showModal();
    else dialog.open = true;
    return () => dialog.close?.();
  }, []);

  return createPortal(
    <dialog ref={ref} className="image-viewer" aria-label={`图片预览 ${filename}`}
      onCancel={event => { event.preventDefault(); onClose(); }}
      onClick={event => { if (event.target === event.currentTarget) onClose(); }}>
      <header>
        <span title={filename}>{filename}</span>
        <button type="button" aria-label="关闭图片预览" onClick={onClose}><X size={22} /></button>
      </header>
      <img alt={filename} src={failed ? thumbnail : full || thumbnail} onError={() => setDecodeError(true)} />
      {typeof source === "string" && !full && !failed &&
        <LoaderCircle className="spin" aria-label="正在加载原图" size={22} />}
      {failed && <span role="status">原图暂不可用，当前显示缩略图</span>}
    </dialog>,
    document.body,
  );
}

export function ChatImage({ filename, source, compact = false }: ImageProps & { compact?: boolean }) {
  const ref = useRef<HTMLDivElement>(null);
  const [visible, setVisible] = useState(typeof source !== "string" || typeof IntersectionObserver === "undefined");
  const [expanded, setExpanded] = useState(false);
  const [decodeError, setDecodeError] = useState(false);
  const url = useImageUrl(visible ? source : null);
  useEffect(() => {
    if (visible) return;
    const element = ref.current!;
    const observer = new IntersectionObserver(entries => {
      if (entries.some(entry => entry.isIntersecting)) setVisible(true);
    }, { root: element.closest(".message-pane"), rootMargin: "320px 0px" });
    observer.observe(element);
    return () => observer.disconnect();
  }, [visible]);

  return (
    <div className={compact ? "chat-image compact" : "chat-image"} ref={ref}>
      {decodeError || url === null ? (
        <div className="message-file" title="图片预览不可用">
          <ImageOff size={20} aria-label="图片预览不可用" />
          {!compact && <div><strong>{filename}</strong><small>图片预览不可用</small></div>}
        </div>
      ) : !url ? (
        <div className="chat-image-loading"><LoaderCircle className="spin" size={18} aria-label="加载图片" /></div>
      ) : (
        <button type="button" className="chat-image-button" aria-haspopup="dialog" aria-label={`放大查看 ${filename}`}
          title={`放大查看 ${filename}`} onClick={() => setExpanded(true)}>
          <img alt={filename} src={url} decoding="async" onError={() => setDecodeError(true)} />
          {!compact && <span><span>{filename}</span><Maximize2 size={15} /></span>}
        </button>
      )}
      {expanded && url && <ImageViewer filename={filename} source={source} thumbnail={url} onClose={() => setExpanded(false)} />}
    </div>
  );
}
