import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import React from 'react';
import { afterEach, describe, expect, test, vi } from 'vitest';

import { BrandAssistant } from './components/BrandAssistant';
import { LocaleProvider } from './locales';

describe('BrandAssistant MCP connect guide', () => {
  afterEach(() => {
    localStorage.clear();
    vi.restoreAllMocks();
  });

  test('renders MCP URL, copy button, OAuth trigger, and Gemini/ChatGPT/Claude links', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(window, 'isSecureContext', { value: true, configurable: true });
    Object.assign(navigator, { clipboard: { writeText } });

    const onOpenMcpOAuth = vi.fn();
    const onSelectHistory = vi.fn();

    render(
      <LocaleProvider>
        <BrandAssistant
          mcpUrl="https://aibrand.zen-labs.link/mcp"
          onOpenMcpOAuth={onOpenMcpOAuth}
          onSelectHistory={onSelectHistory}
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

    fireEvent.click(screen.getByRole('tab', { name: /Lịch sử phân tích|Analysis History/i }));
    expect(onSelectHistory).toHaveBeenCalledTimes(1);
  });
});
