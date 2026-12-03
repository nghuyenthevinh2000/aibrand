import { IonIcon } from '@ionic/react';
import { checkmarkOutline, copyOutline, openOutline } from 'ionicons/icons';
import React, { useEffect, useRef, useState } from 'react';

import { copyToClipboard } from '../analysis/format';
import { apiJson } from '../api';
import { useLocale } from '../locales';
import './BrandAssistant.css';

export type AnalyzerViewMode = 'scout' | 'history';

export type McpGuideCardProps = {
  mcpUrl?: string;
  onOpenMcpOAuth?: () => void;
  mcpClientLoading?: boolean;
  hideTitle?: boolean;
};

type BrandAssistantProps = {
  activeView?: AnalyzerViewMode;
  showHistory?: boolean;
  hideScoutForm?: boolean;
  blocked?: boolean;
  onSelectScout?: () => void;
  onSelectHistory?: () => void;
  onContinueToResults?: () => void;
  onRunBrandAnalysis?: (focus: string, keywords: string[]) => void;
};

const MCP_CLIENTS = [
  { id: 'gemini', url: 'https://gemini.google.com/customize/connectors', image: '/mcp_gemini.png' },
  { id: 'chatgpt', url: 'https://chatgpt.com/plugins', image: '/mcp_chatgpt.png' },
  { id: 'claude', url: 'https://claude.ai/plugins', image: '/mcp_claude.png' },
  { id: 'grok', url: 'https://grok.com/?_s=connectors', image: '/mcp_grok.png' },
] as const;

export const McpGuideCard: React.FC<McpGuideCardProps> = ({
  mcpUrl,
  onOpenMcpOAuth,
  mcpClientLoading = false,
  hideTitle = false,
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
    <div className="mcp-guide-card">
      <div className="mcp-guide-head">
        {!hideTitle && <h2 className="mcp-guide-title">{m.title}</h2>}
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
  );
};

export const BrandAssistant: React.FC<BrandAssistantProps> = ({
  activeView,
  showHistory = false,
  hideScoutForm = false,
  blocked = false,
  onSelectScout,
  onSelectHistory,
  onContinueToResults,
  onRunBrandAnalysis,
}) => {
  const { locale, t } = useLocale();
  const m = t.analyzer.brandAssistant;
  const currentView: AnalyzerViewMode = activeView ?? (showHistory ? 'history' : 'scout');
  const isHistory = currentView === 'history';

  const [focusInput, setFocusInput] = useState('');
  const [scouting, setScouting] = useState(false);
  const [scoutError, setScoutError] = useState<string | null>(null);

  const handleScoutSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const focus = focusInput.trim();
    if (!focus || scouting || blocked) return;
    setScouting(true);
    setScoutError(null);
    try {
      const res = await apiJson<{
        ok: boolean;
        focus?: string;
        model?: string;
        keywords?: string[];
        reply?: string;
        error?: string;
      }>('/api/brand-scout', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ focus, language: locale }),
      });
      const keywords = Array.isArray(res.keywords) ? res.keywords.filter(Boolean) : [];
      if (!res.ok || (keywords.length === 0 && !res.reply)) {
        throw new Error(res.error || m.scoutError);
      }
      const resolvedFocus = res.focus || focus;
      onRunBrandAnalysis?.(resolvedFocus, keywords);
    } catch (err: unknown) {
      setScoutError(err instanceof Error ? err.message : m.scoutError);
    } finally {
      setScouting(false);
    }
  };

  return (
    <section
      className={`panel keyword-search-panel ${isHistory || hideScoutForm ? '' : 'brand-assistant-full'}`}
      id="brand-assistant"
    >
      <div className="brand-mode-tabs" role="tablist">
        {onSelectScout && (
          <button
            type="button"
            role="tab"
            aria-selected={currentView === 'scout'}
            className={`brand-mode-btn ${currentView === 'scout' ? 'active' : ''}`}
            onClick={onSelectScout}
          >
            {m.scoutTab}
          </button>
        )}
        {onSelectHistory && (
          <button
            type="button"
            role="tab"
            aria-selected={isHistory}
            className={`brand-mode-btn ${isHistory ? 'active' : ''}`}
            onClick={onSelectHistory}
          >
            {m.historyTab}
          </button>
        )}
      </div>

      {currentView === 'scout' && !hideScoutForm && onContinueToResults && (
        <button type="button" className="scout-nav-btn scout-continue-btn" onClick={onContinueToResults}>
          {m.scoutContinue}
        </button>
      )}

      {currentView === 'scout' && !hideScoutForm && (
        <div className="brand-scout-center">
          <form className="brand-scout-box" onSubmit={handleScoutSubmit}>
            <label htmlFor="brand-scout-input" className="brand-scout-question">
              {m.scoutPrompt}
            </label>
            <div className="brand-scout-input-row">
              <input
                id="brand-scout-input"
                type="text"
                className="brand-scout-input"
                placeholder={m.scoutPlaceholder}
                value={focusInput}
                onChange={(e) => setFocusInput(e.target.value)}
                disabled={scouting}
              />
              <button type="submit" className="primary small" disabled={blocked || scouting || !focusInput.trim()}>
                {scouting ? m.scoutLoading : m.scoutSubmit}
              </button>
            </div>
          </form>

          {scoutError && <div className="alert error brand-scout-feedback">{scoutError}</div>}
        </div>
      )}
    </section>
  );
};
