'use client';

import { useEffect, useState } from 'react';
import { usePathname, useRouter } from 'next/navigation';
import { useApp } from '@/lib/context';
import { getAuthToken, isPendingUser } from '@/lib/api';
import Nav from '@/components/nav';
import ChatWidget from '@/components/chat-widget';
import ConnectionWorkflow from '@/components/connection-workflow';

const SIDEBAR_STORAGE_KEY = 'karix_sidebar_collapsed';

export default function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const { account, channel, currentUser, authLoading, refreshSession } = useApp();
  const isAuthPage = pathname === '/login' || pathname === '/signup';
  const hasWorkspace = !authLoading && Boolean(currentUser) && !isPendingUser(currentUser);
  const [retryingSession, setRetryingSession] = useState(false);
  const [sessionError, setSessionError] = useState<string | null>(null);
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);

  useEffect(() => {
    try {
      setSidebarCollapsed(window.localStorage.getItem(SIDEBAR_STORAGE_KEY) === '1');
    } catch {
      // Ignore storage failures in restricted contexts.
    }
  }, []);

  const toggleSidebar = () => {
    setSidebarCollapsed((prev) => {
      const next = !prev;
      try {
        window.localStorage.setItem(SIDEBAR_STORAGE_KEY, next ? '1' : '0');
      } catch {
        // Ignore storage failures in restricted contexts.
      }
      return next;
    });
  };

  const retrySession = async () => {
    if (retryingSession) return;
    setRetryingSession(true);
    setSessionError(null);
    try {
      await refreshSession();
    } catch {
      setSessionError('Session verification is still unavailable. Your sign-in is retained; retry when the service is ready.');
    } finally {
      setRetryingSession(false);
    }
  };

  const scopeKey = `${currentUser?.id ?? ''}:${currentUser?.tenant_id ?? ''}:${account}:${channel}`;
  useEffect(() => {
    if (authLoading || isAuthPage) return;
    if (!currentUser && !getAuthToken()) router.replace('/login');
    else if (isPendingUser(currentUser)) router.replace('/signup');
  }, [authLoading, currentUser, isAuthPage, router]);

  useEffect(() => {
    window.scrollTo(0, 0);
  }, [scopeKey]);

  if (!isAuthPage && !hasWorkspace) {
    if (!authLoading && getAuthToken()) {
      return (
        <main className="min-h-screen flex items-center justify-center p-6">
          <div className="max-w-md space-y-4 rounded-xl border border-amber-200 bg-amber-50 p-6 text-sm text-gray-800">
            <h1 className="font-medium">Session verification unavailable</h1>
            <p role="alert">{sessionError || 'The service could not verify your session. Your sign-in is retained, and protected workspace data stays hidden until verification succeeds.'}</p>
            <button type="button" onClick={() => { void retrySession(); }} disabled={retryingSession} className="rounded-lg bg-brand-600 px-4 py-2 font-medium text-white disabled:opacity-50">
              {retryingSession ? 'Checking your session...' : 'Retry session verification'}
            </button>
          </div>
        </main>
      );
    }
    return <div className="min-h-screen flex items-center justify-center text-sm text-gray-500" role="status">{authLoading ? 'Checking your session...' : 'Redirecting to your account...'}</div>;
  }

  return (
    <>
      {!isAuthPage && <a href="#workspace-main" className="workspace-skip-link">Skip to content</a>}
      {!isAuthPage && <Nav collapsed={sidebarCollapsed} onToggleCollapse={toggleSidebar} />}
      <main id="workspace-main" tabIndex={-1} className={isAuthPage ? 'min-h-screen' : `workspace-shell min-w-0 transition-[margin] duration-200 ${sidebarCollapsed ? 'md:ml-[72px]' : 'md:ml-64'} focus:outline-none`}>
        {isAuthPage ? (
          children
        ) : (
          <div className="flex flex-col min-h-screen">
            <div key={scopeKey} className="workspace-content p-4 pb-24 sm:p-6 sm:pb-20 xl:p-8 xl:pb-20 flex-1 min-w-0">
              <ConnectionWorkflow key={pathname} enabled={pathname === '/submit' || pathname === '/briefs'} showUploadSample={pathname === '/submit'}>{children}</ConnectionWorkflow>
            </div>
          </div>
        )}
      </main>
      {!isAuthPage && <ChatWidget />}
    </>
  );
}
