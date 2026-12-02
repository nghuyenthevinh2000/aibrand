import { IonIcon } from '@ionic/react';
import { checkmarkOutline, copyOutline, openOutline } from 'ionicons/icons';
import React, { useEffect, useRef, useState } from 'react';

import { copyToClipboard } from '../analysis/format';
import { useLocale } from '../locales';
import './BrandAssistant.css';

type BrandAssistantProps = {
  showHistory?: boolean;
  onSelectHistory?: () => void;
  onSelectChat?: () => void;
  mcpUrl?: string;
  onOpenMcpOAuth?: () => void;
  mcpClientLoading?: boolean;
};

const MCP_CLIENTS = [
  { id: 'gemini', url: 'https://gemini.google.com/customize/connectors', image: '/mcp_gemini.png' },
  { id: 'chatgpt', url: 'https://chatgpt.com/plugins', image: '/mcp_chatgpt.png' },
  { id: 'claude', url: 'https://claude.ai/plugins', image: '/mcp_claude.png' },
  { id: 'grok', url: 'https://grok.com/?_s=connectors', image: '/mcp_grok.png' },
] as const;

export const BrandAssistant: React.FC<BrandAssistantProps> = ({
  showHistory = false,
  onSelectHistory,
  onSelectChat,
  mcpUrl,
  onOpenMcpOAuth,
  mcpClientLoading = false,
}) => {
  const { t } = useLocale();
  const m = t.analyzer.brandAssistant;
  const [copied, setCopied] = useState(false);
  const copiedTimerRef = useRef<number | null>(null);

  const resolvedMcpUrl =
    mcpUrl || (typeof window !== 'undefined' ? `${window.location.origin}/mcp` : 'https://aibrand.zen-labs.link/mcp');

  useEffect(() => {
    return () => {
      if (copiedTimerRef.current !== null) window.clearTimeout(copiedTimerRef.current);
    };
  }, []);

  const handleCopyUrl = () => {
    void copyToClipboard(resolvedMcpUrl)
      .then(() => {
        setCopied(true);
        if (copiedTimerRef.current !== null) window.clearTimeout(copiedTimerRef.current);
        copiedTimerRef.current = window.setTimeout(() => {
          setCopied(false);
          copiedTimerRef.current = null;
        }, 1600);
      })
      .catch(() => {});
  };

  return (
    <section className={`panel keyword-search-panel ${showHistory ? '' : 'brand-assistant-full'}`} id="brand-assistant">
      <div className="brand-mode-tabs" role="tablist">
        <button
          type="button"
          role="tab"
          aria-selected={!showHistory}
          className={`brand-mode-btn ${!showHistory ? 'active' : ''}`}
          onClick={onSelectChat}
        >
          {m.tabLabel}
        </button>
        {onSelectHistory && (
          <button
            type="button"
            role="tab"
            aria-selected={Boolean(showHistory)}
            className={`brand-mode-btn ${showHistory ? 'active' : ''}`}
            onClick={onSelectHistory}
          >
            {m.historyTab}
          </button>
        )}
      </div>

      {!showHistory && (
        <div className="mcp-guide-card">
          <div className="mcp-guide-head">
            <h2 className="mcp-guide-title">{m.title}</h2>
            <p className="mcp-guide-subtitle muted">{m.subtitle}</p>
          </div>

          <div className="mcp-url-box">
            <span className="mcp-url-label">{m.mcpUrlLabel}</span>
            <div className="mcp-url-row">
              <code className="mcp-url-code">{resolvedMcpUrl}</code>
              <button
                type="button"
                className="ghost small mcp-copy-btn"
                aria-label={copied ? m.copiedToast : m.copyUrlBtn}
                onClick={handleCopyUrl}
              >
                <IonIcon icon={copied ? checkmarkOutline : copyOutline} aria-hidden="true" />
                <span>{copied ? m.copiedToast : m.copyUrlBtn}</span>
              </button>
            </div>
            {onOpenMcpOAuth && (
              <div className="mcp-oauth-row">
                <button type="button" className="ghost small" onClick={onOpenMcpOAuth} disabled={mcpClientLoading}>
                  {mcpClientLoading ? m.oauthLoading : m.oauthBtn}
                </button>
              </div>
            )}
          </div>

          <div className="mcp-clients-section">
            <h3 className="mcp-clients-heading">{m.clientsHeading}</h3>
            <div className="mcp-guide-links">
              {MCP_CLIENTS.map(({ id, url, image }) => {
                const info = m.clients[id];
                return (
                  <a key={id} href={url} target="_blank" rel="noopener noreferrer" className="mcp-client-card">
                    <div className="mcp-client-head">
                      <strong className="mcp-client-name">{info.name}</strong>
                      <span className="mcp-client-open">
                        {m.openLinkBtn}
                        <IonIcon icon={openOutline} aria-hidden="true" />
                      </span>
                    </div>
                    <p className="mcp-client-desc muted">{info.desc}</p>
                    {image && <img src={image} alt={info.name} className="mcp-client-img" loading="lazy" />}
                    <span className="mcp-client-url">{url}</span>
                  </a>
                );
              })}
            </div>
          </div>
        </div>
      )}
    </section>
  );
};
