import type { ReactNode } from "react";

export function GatewayMark({ size = 28 }: { size?: number }) {
  return <svg aria-hidden="true" width={size} height={size} viewBox="0 0 32 32" fill="currentColor">
    <path d="M3 8.2 16 1l13 7.2-6 3.4-7-3.9-7 3.9V21l-6-3.4z" />
    <path d="m29 11-6 3.3v6.3l-7 3.9L3 17.2v6.9L16 31l13-7.2z" opacity=".78" />
    <path d="m11.6 13.1 4.4-2.5 5 2.8-5 2.8v5.2l-4.4-2.6z" />
  </svg>;
}

export function Brand() {
  return <div className="brand-mark"><GatewayMark />AI安全护栏</div>;
}

export function AuthLayout({ children }: { children: ReactNode }) {
  return (
    <main className="login-screen">
      <section className="login-cover" aria-label="Enterprise AI Security Gateway">
        <Brand />
        <div className="login-title">
          <h1>企业 AI 安全网关</h1>
          <p>Enterprise AI Security Gateway</p>
        </div>
        <svg className="login-art" viewBox="0 0 660 480" preserveAspectRatio="xMidYMid slice" fill="none" aria-hidden="true">
          <g stroke="currentColor" strokeWidth="1.2">
            {Array.from({ length: 24 }, (_, i) => (
              <path key={i} d="M-40 498V167L269 12l305 154v355"
                transform={`translate(${i * 14} ${i * 9})`} opacity={0.18 + i * 0.03} />
            ))}
          </g>
          <path d="M269 12 574 166V520H269Z" fill="var(--accent)" opacity=".16" />
          <path d="M75 510V332L403 164l318 160v192" fill="var(--charcoal)" opacity=".92" />
          <g stroke="var(--accent)" strokeWidth="1">
            {Array.from({ length: 21 }, (_, i) => (
              <path key={i} d="M75 510V332L403 164l318 160v192"
                transform={`translate(${i * -13} ${i * 9})`} opacity={0.95 - i * 0.04} />
            ))}
          </g>
        </svg>
      </section>
      <section className="login-body">
        <div className="login-panel">{children}</div>
      </section>
    </main>
  );
}
