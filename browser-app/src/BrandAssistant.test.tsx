import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import React from 'react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, test, vi } from 'vitest';

import { BrandAssistant, McpGuideCard } from './components/BrandAssistant';
import { LocaleProvider } from './locales';
import Home from './pages/Home';

describe('BrandAssistant MCP connect guide', () => {
  afterEach(() => {
    delete (globalThis as Record<string, unknown>).__E2E_TEST_USER__;
    localStorage.clear();
    vi.restoreAllMocks();
  });

  test('renders MCP URL, copy button, OAuth trigger, and Gemini/ChatGPT/Claude links', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(window, 'isSecureContext', { value: true, configurable: true });
    Object.assign(navigator, { clipboard: { writeText } });

    const onOpenMcpOAuth = vi.fn();

    render(
      <LocaleProvider>
        <McpGuideCard
          mcpUrl="https://aibrand.zen-labs.link/mcp"
          onOpenMcpOAuth={onOpenMcpOAuth}
        />
      </LocaleProvider>,
    );

    expect(screen.getByText('https://aibrand.zen-labs.link/mcp')).toBeInTheDocument();

    const geminiLink = screen.getByRole('link', { name: /Gemini/i });
    const chatgptLink = screen.getByRole('link', { name: /ChatGPT/i });
    const claudeLink = screen.getByRole('link', { name: /Claude/i });
    const grokLink = screen.getByRole('link', { name: /Grok/i });

    expect(geminiLink).toHaveAttribute('href', 'https://gemini.google.com/customize/connectors');
    expect(geminiLink).toHaveAttribute('target', '_blank');
    expect(chatgptLink).toHaveAttribute('href', 'https://chatgpt.com/plugins');
    expect(chatgptLink).toHaveAttribute('target', '_blank');
    expect(claudeLink).toHaveAttribute('href', 'https://claude.ai/plugins');
    expect(claudeLink).toHaveAttribute('target', '_blank');
    expect(grokLink).toHaveAttribute('href', 'https://grok.com/?_s=connectors');
    expect(grokLink).toHaveAttribute('target', '_blank');

    expect(screen.getByAltText('Gemini')).toHaveAttribute('src', '/mcp_gemini.png');
    expect(screen.getByAltText('ChatGPT')).toHaveAttribute('src', '/mcp_chatgpt.png');
    expect(screen.getByAltText('Claude')).toHaveAttribute('src', '/mcp_claude.png');
    expect(screen.getByAltText('Grok')).toHaveAttribute('src', '/mcp_grok.png');

    fireEvent.click(screen.getByRole('button', { name: /Sao chép|Copy/i }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith('https://aibrand.zen-labs.link/mcp'));

    fireEvent.click(screen.getByRole('button', { name: /OAuth Client ID/i }));
    expect(onOpenMcpOAuth).toHaveBeenCalledTimes(1);
  });

  test('renders Brand Scout tab with centered focus input and wires submission to /api/brand-scout', async () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(
        JSON.stringify({
          ok: true,
          focus: 'skincare tối giản',
          model: 'auto',
          keywords: ['skincare tối giản', 'minimalist skincare', 'chăm da 3 bước'],
          reply: 'skincare tối giản, minimalist skincare, chăm da 3 bước',
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      ),
    );

    const onRunBrandAnalysis = vi.fn();

    render(
      <LocaleProvider>
        <BrandAssistant
          activeView="scout"
          onSelectScout={vi.fn()}
          onSelectHistory={vi.fn()}
          onRunBrandAnalysis={onRunBrandAnalysis}
        />
      </LocaleProvider>,
    );

    const tabs = screen.getAllByRole('tab');
    expect(tabs).toHaveLength(2);
    expect(tabs[0]).toHaveTextContent('Brand Scout');
    expect(tabs[0]).toHaveAttribute('aria-selected', 'true');

    const input = screen.getByLabelText(/Bạn muốn tập trung vào brand nào\?|What brand you want to focus\?/i);
    fireEvent.change(input, { target: { value: 'skincare tối giản' } });
    fireEvent.click(screen.getByRole('button', { name: 'Brand Scout' }));

    await waitFor(() => {
      expect(onRunBrandAnalysis).toHaveBeenCalledWith('skincare tối giản', [
        'skincare tối giản',
        'minimalist skincare',
        'chăm da 3 bước',
      ]);
    });
    expect(document.querySelector('#brand-assistant > div.brand-scout-center > div.brand-scout-result')).toBeNull();
    expect(fetchSpy).toHaveBeenCalledWith(
      '/api/brand-scout',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({ focus: 'skincare tối giản', language: 'vi' }),
      }),
    );
  });

  test('opens MCP integration guide popup from button in profile panel', async () => {
    (globalThis as Record<string, unknown>).__E2E_TEST_USER__ = {
      uid: 'uid_profile_mcp',
      email: 'mcp@example.com',
      displayName: 'MCP Tester',
      providerData: [],
      getIdToken: async () => 'tok',
    };
    localStorage.setItem('aibrand-tour-done-uid_profile_mcp', '1');
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(JSON.stringify({ ok: true, topics: [], jobs: [], reels: [], media: [], balance: 0 }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    );

    render(
      <MemoryRouter initialEntries={['/']}>
        <Home />
      </MemoryRouter>,
    );

    fireEvent.click(screen.getByRole('tab', { name: /Hồ sơ|Profile/i }));

    const btn = await waitFor(() => {
      const el = document.querySelector('section.panel.profile .mcp-guide-btn') as HTMLButtonElement | null;
      expect(el).not.toBeNull();
      return el!;
    });

    fireEvent.click(btn);
    expect(screen.getByRole('dialog')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /Gemini/i })).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /Đóng|Close/i }));
    expect(screen.queryByRole('dialog')).toBeNull();
  });
});
