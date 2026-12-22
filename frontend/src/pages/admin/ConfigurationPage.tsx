import { FormEvent, useEffect, useMemo, useState } from "react";
import { FolderCog, Save } from "lucide-react";
import { apiFetch } from "../../api/client";
import type { FileStorageSettings } from "../../api/types";
import { PageTitle } from "../../components/PageTitle";

type StorageProfile = FileStorageSettings["active_storage_profile"];

export function ConfigurationPage() {
  const [settings, setSettings] = useState<FileStorageSettings | null>(null);
  const [activeProfile, setActiveProfile] = useState<StorageProfile>("windows");
  const [windowsPath, setWindowsPath] = useState("");
  const [linuxPath, setLinuxPath] = useState("");
  const [perUserSubdirectories, setPerUserSubdirectories] = useState(true);
  const [status, setStatus] = useState("");
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    loadSettings().catch((exc) => setStatus(exc instanceof Error ? exc.message : "文件配置加载失败。"));
  }, []);

  async function loadSettings() {
    const data = await apiFetch<FileStorageSettings>("/api/file-review/settings");
    hydrate(data);
  }

  function hydrate(data: FileStorageSettings) {
    setSettings(data);
    setActiveProfile(data.active_storage_profile);
    setWindowsPath(data.windows_storage_path);
    setLinuxPath(data.linux_storage_path);
    setPerUserSubdirectories(data.per_user_subdirectories);
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    setSaving(true);
    setStatus("");
    try {
      const data = await apiFetch<FileStorageSettings>("/api/file-review/settings", {
        method: "PUT",
        body: JSON.stringify({
          active_storage_profile: activeProfile,
          windows_storage_path: windowsPath,
          linux_storage_path: linuxPath,
          per_user_subdirectories: perUserSubdirectories,
        }),
      });
      hydrate(data);
      setStatus("文件配置已保存。");
    } catch (exc) {
      setStatus(exc instanceof Error ? exc.message : "文件配置保存失败。");
    } finally {
      setSaving(false);
    }
  }

  const effectivePath = useMemo(() => {
    return activeProfile === "windows" ? windowsPath : linuxPath;
  }, [activeProfile, linuxPath, windowsPath]);

  return (
    <>
      <PageTitle title="文件配置" subtitle="设置不同运行环境下的上传目录与文件存放方式" />
      <form className="panel form-stack configuration-form" onSubmit={submit}>
        <div className="settings-heading">
          <FolderCog size={18} />
          <h2>附件存储</h2>
        </div>

        <div className="settings-pair">
          <label>
            运行环境
            <select value={activeProfile} onChange={(event) => setActiveProfile(event.target.value as StorageProfile)}>
              <option value="windows">Windows</option>
              <option value="linux">Linux</option>
            </select>
          </label>
          <label>
            单个文件上传上限
            <input value={`${settings?.max_upload_mb ?? "-"} MB`} readOnly />
          </label>
        </div>

        <label>
          Windows 存储路径
          <input value={windowsPath} onChange={(event) => setWindowsPath(event.target.value)} />
        </label>
        <label>
          Linux 存储路径
          <input value={linuxPath} onChange={(event) => setLinuxPath(event.target.value)} />
        </label>

        <label className="admin-toggle">
          <input
            type="checkbox"
            checked={perUserSubdirectories}
            onChange={(event) => setPerUserSubdirectories(event.target.checked)}
          />
          按用户名创建独立的存储目录
        </label>

        <div className="configuration-current">
          <span>保存后的存储位置</span>
          <code>{effectivePath || "未设置"}</code>
          <small>{perUserSubdirectories ? "每位用户的文件将存放在以用户名命名的子目录下。" : "所有文件将直接存放在该目录下。"}</small>
        </div>

        <div className="settings-actions">
          <button className="primary-btn" disabled={saving}>
            <Save size={16} />
            {saving ? "保存中…" : "保存配置"}
          </button>
          {status && <div className="status-line" role="status">{status}</div>}
        </div>
      </form>
    </>
  );
}
