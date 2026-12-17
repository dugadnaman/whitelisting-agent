'use client';

import { useEffect, useState } from 'react';
import Link from 'next/link';
import { usePathname } from 'next/navigation';
import { useApp } from '@/lib/context';
import { canUseApparelAttribution } from '@/lib/apparel-attribution';
import DestinationSwitcher from '@/components/DestinationSwitcher';

type NavLink = {
  href: string;
  label: string;
  group: 'whitelisting' | 'campaigns' | 'workspace';
  icon: React.ReactNode;
};

const links: NavLink[] = [
  {
    href: '/briefs',
    label: 'Jira Briefs',
    group: 'whitelisting',
    icon: (
      <svg width="18" height="18" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round">
        <path d="M4 4h12v12H4z" />
        <path d="M4 9h12" />
        <path d="M9 4v12" />
      </svg>
    ),
  },
  {
    href: '/',
    label: 'Dashboard',
    group: 'whitelisting',
    icon: (
      <svg width="18" height="18" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round">
        <rect x="2" y="2" width="7" height="7" rx="1.5" />
        <rect x="11" y="2" width="7" height="7" rx="1.5" />
        <rect x="2" y="11" width="7" height="7" rx="1.5" />
        <rect x="11" y="11" width="7" height="7" rx="1.5" />
      </svg>
    ),
  },
  {
    href: '/submit',
    label: 'Upload Templates',
    group: 'whitelisting',
    icon: (
      <svg width="18" height="18" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round">
        <path d="M10 3v10M6 9l4 4 4-4M3 15h14" />
      </svg>
    ),
  },
  {
    href: '/activity',
    label: 'Activity Logs',
    group: 'whitelisting',
    icon: (
      <svg width="18" height="18" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round">
        <circle cx="10" cy="10" r="7" />
        <polyline points="10 6 10 10 13 13" />
      </svg>
    ),
  },
  {
    href: '/moengage-campaigns',
    label: 'MoEngage Campaigns',
    group: 'campaigns',
    icon: (
      <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">
        <path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" />
        <path d="M8 10h.01" />
        <path d="M12 10h.01" />
        <path d="M16 10h.01" />
      </svg>
    ),
  },
  {
    href: '/work-management',
    label: 'Work Management',
    group: 'campaigns',
    icon: (
      <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round">
        <rect x="3" y="4" width="18" height="18" rx="2" ry="2" />
        <line x1="16" y1="2" x2="16" y2="6" />
        <line x1="8" y1="2" x2="8" y2="6" />
        <line x1="3" y1="10" x2="21" y2="10" />
        <path d="m9 16 2 2 4-4" />
      </svg>
    ),
  },
  {
    href: '/moengage-ops',
    label: 'MoEngage Ops',
    group: 'campaigns',
    icon: (
      <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round">
        <path d="M3 12h4l3-7 4 14 3-7h4" />
      </svg>
    ),
  },
  {
    href: '/apparel/attribution',
    label: 'Apparel Attribution',
    group: 'campaigns',
    icon: (
      <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round">
        <path d="M3 3v18h18" />
        <path d="M7 17v-4M12 17V7M17 17v-7" />
      </svg>
    ),
  },
  {
    href: '/tata/click-count',
    label: 'Tata Click Counts',
    group: 'campaigns',
    icon: (
      <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round">
        <path d="M4 4l7 16 2.5-6.5L20 11 4 4z" />
      </svg>
    ),
  },
  {
    href: '/settings',
    label: 'Settings',
    group: 'workspace',
    icon: (
      <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round">
        <circle cx="12" cy="12" r="3" />
        <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09a1.65 1.65 0 0 0-1-1.51 1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09a1.65 1.65 0 0 0 1.51-1 1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33h.09a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82v.09a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z" />
      </svg>
    ),
  },
];

const GROUP_TITLES: Record<NavLink['group'], string> = {
  whitelisting: 'Whitelisting',
  campaigns: 'Campaigns & Reporting',
  workspace: 'Workspace',
};

export default function Nav({
  collapsed = false,
  onToggleCollapse,
}: {
  collapsed?: boolean;
  onToggleCollapse?: () => void;
}) {
  const pathname = usePathname();
  const [mobileOpen, setMobileOpen] = useState(false);
  useEffect(() => { setMobileOpen(false); }, [pathname]);
  useEffect(() => {
    if (mobileOpen) document.getElementById('workspace-navigation-close')?.focus();
  }, [mobileOpen]);
  const {
    account,
    user,
    currentUser,
    logout,
  } = useApp();
  const canViewAll = currentUser?.role === 'superadmin';
  const isTataScope = Boolean(currentUser && (
    currentUser.tenant_id === 'tata' ||
    (canViewAll && ['all', 'tata', 'tcl_promo', 'tcl_trans', 'tchfl', 'wealth', 'moneyfy'].includes(account))
  ));
  const isApparelScope = canUseApparelAttribution(currentUser, account);

  const visibleLinks = links.filter((link) => {
    if (link.href === '/briefs' && !isTataScope) return false;
    if (link.href === '/apparel/attribution' && !isApparelScope) return false;
    if (link.href === '/tata/click-count' && !isTataScope) return false;
    if (link.href === '/moengage-ops' && !isTataScope) return false;
    return true;
  });

  if (pathname === '/login' || pathname === '/signup') {
    return null;
  }

  const groups: NavLink['group'][] = ['whitelisting', 'campaigns', 'workspace'];

  return (
    <>
    <header className="workspace-chrome md:hidden sticky top-0 z-40 h-14 flex items-center justify-between gap-3 border-b border-gray-200 px-4">
      <div className="flex items-center gap-2.5 min-w-0">
        <img src="/logo.svg" alt="Attributics" className="w-7 h-7 rounded-lg shadow-xs shrink-0" />
        <span className="font-medium text-gray-900 truncate">Attributics</span>
      </div>
      <button id="workspace-menu-toggle" type="button" aria-controls="workspace-navigation" aria-expanded={mobileOpen} onClick={() => setMobileOpen((open) => !open)} className="shrink-0 rounded-lg border border-gray-300 px-3 py-1.5 text-sm font-medium text-gray-700 focus-visible:ring-2 focus-visible:ring-brand-500">Menu</button>
    </header>
    {mobileOpen && <button type="button" aria-label="Close navigation" onClick={() => { setMobileOpen(false); document.getElementById('workspace-menu-toggle')?.focus(); }} className="md:hidden fixed inset-0 z-40 bg-black/30" />}
    <aside id="workspace-navigation" aria-label="Workspace navigation" role={mobileOpen ? 'dialog' : undefined} aria-modal={mobileOpen || undefined} onKeyDown={(event) => {
      if (event.key === 'Escape') {
        setMobileOpen(false);
        document.getElementById('workspace-menu-toggle')?.focus();
      }
      if (mobileOpen && event.key === 'Tab') {
        const items = event.currentTarget.querySelectorAll<HTMLElement>('a[href], button:not([disabled])');
        const first = items[0];
        const last = items[items.length - 1];
        if ((event.shiftKey && document.activeElement === first) || (!event.shiftKey && document.activeElement === last)) {
          event.preventDefault();
          (event.shiftKey ? last : first)?.focus();
        }
      }
    }} className={`fixed top-0 left-0 w-64 ${collapsed ? 'md:w-[72px]' : 'md:w-64'} h-dvh overflow-y-auto overflow-x-hidden bg-[#141417] text-gray-100 border-r border-white/[0.08] flex-col z-50 md:z-30 transition-[width] duration-200 ${mobileOpen ? 'flex' : 'hidden md:flex'}`}>
      <button id="workspace-navigation-close" type="button" onClick={() => { setMobileOpen(false); document.getElementById('workspace-menu-toggle')?.focus(); }} className="md:hidden self-end rounded-lg border border-white/15 bg-white/10 text-gray-200 hover:bg-white/15 m-3 px-3 py-2 text-sm font-medium">Close navigation</button>

      {/* Brand + Collapse Toggle */}
      <div className={collapsed ? 'px-4 py-4 md:flex md:flex-col md:items-center md:gap-2.5' : 'px-4 py-4 flex items-center justify-between gap-2'}>
        <div className="flex items-center gap-2.5 min-w-0">
          <img src="/logo.svg" alt="Attributics" className="w-8 h-8 rounded-lg shrink-0" />
          <div className={collapsed ? 'min-w-0 md:hidden' : 'min-w-0'}>
            <div className="font-heading text-[15px] font-semibold tracking-tight text-white leading-tight truncate">Attributics</div>
            <div className="text-[11.5px] text-gray-400 leading-snug mt-0.5 truncate">Campaign operations</div>
          </div>
        </div>
        {onToggleCollapse && (
          <button
            type="button"
            onClick={onToggleCollapse}
            aria-label={collapsed ? 'Expand sidebar' : 'Collapse sidebar'}
            title={collapsed ? 'Expand sidebar' : 'Collapse sidebar'}
            className="hidden md:inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-md border border-transparent text-gray-400 hover:border-white/[0.1] hover:bg-white/[0.07] hover:text-white transition-colors"
          >
            <svg width="16" height="16" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round">
              {collapsed ? <path d="M8 5l5 5-5 5" /> : <path d="M12 5l-5 5 5 5" />}
            </svg>
          </button>
        )}
      </div>

      {/* Unified Workspace / Destination Switcher */}
      <DestinationSwitcher collapsed={collapsed} />

      {/* Navigation Links */}
      <nav className="flex-1 px-3 pb-4 space-y-4" aria-label="Main navigation">
        {groups.map((groupKey, groupIdx) => {
          const groupItems = visibleLinks.filter((link) => link.group === groupKey);
          if (!groupItems.length && groupKey !== 'workspace') return null;

          return (
            <div key={groupKey} className="space-y-0.5">
              <div className={collapsed ? 'px-3 pb-1.5 text-[10px] font-semibold uppercase tracking-[0.08em] text-gray-500 md:hidden' : 'px-3 pb-1.5 text-[10px] font-semibold uppercase tracking-[0.08em] text-gray-500'}>
                {GROUP_TITLES[groupKey]}
              </div>
              {collapsed && groupIdx > 0 && (
                <div className="hidden md:block mx-2 my-2 border-t border-white/[0.08]" aria-hidden="true" />
              )}
              {groupItems.map((link) => {
                const isApparelCampaigns = link.href === '/moengage-campaigns' && isApparelScope;
                const href = isApparelCampaigns ? '/apparel/campaigns' : link.href;
                const label = isApparelCampaigns ? 'WhatsApp Drafts' : link.label;
                const active = href === '/' ? pathname === '/' : pathname.startsWith(href);
                return (
                  <Link
                    key={link.href}
                    href={href}
                    onClick={() => setMobileOpen(false)}
                    aria-current={active ? 'page' : undefined}
                    title={collapsed ? label : undefined}
                    aria-label={collapsed ? label : undefined}
                    className={`workspace-nav-link group flex items-center gap-2.5 px-3 py-2 md:py-1.5 rounded-lg text-[13.5px] transition-colors ${
                      collapsed ? 'md:justify-center md:px-0' : ''
                    } ${
                      active
                        ? 'font-semibold bg-white/[0.09] text-white ring-1 ring-white/[0.08]'
                        : 'font-medium text-gray-300 hover:bg-white/[0.05] hover:text-white'
                    }`}
                  >
                    <span aria-hidden="true" className={`shrink-0 transition-colors ${active ? 'text-brand-400' : 'text-gray-400 group-hover:text-gray-200'}`}>{link.icon}</span>
                    <span className={collapsed ? 'truncate md:hidden' : 'truncate'}>{label}</span>
                  </Link>
                );
              })}

              {groupKey === 'workspace' && (
                <button
                  type="button"
                  title={collapsed ? 'AI Copilot (⌘K)' : undefined}
                  aria-label={collapsed ? 'Open AI Copilot (⌘K)' : undefined}
                  onClick={() => {
                    setMobileOpen(false);
                    window.dispatchEvent(new CustomEvent('toggle-copilot'));
                  }}
                  className={`workspace-nav-link group w-full flex items-center justify-between px-3 py-2 md:py-1.5 rounded-lg text-[13.5px] font-medium text-gray-300 hover:bg-white/[0.05] hover:text-white transition-colors text-left ${
                    collapsed ? 'md:justify-center md:px-0' : ''
                  }`}
                >
                  <span className="flex items-center gap-2.5 min-w-0">
                    <svg aria-hidden="true" width="18" height="18" className="shrink-0 text-gray-400 group-hover:text-gray-200 transition-colors" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.5">
                      <path d="M3 4h14v10H8l-5 3V4Z" />
                    </svg>
                    <span className={collapsed ? 'truncate md:hidden' : 'truncate'}>AI Copilot</span>
                  </span>
                  <kbd className={collapsed ? 'px-1.5 py-0.5 bg-white/[0.07] text-[11px] text-gray-300 rounded font-mono border border-white/[0.1] md:hidden' : 'px-1.5 py-0.5 bg-white/[0.07] text-[11px] text-gray-300 rounded font-mono border border-white/[0.1]'}>
                    ⌘K
                  </kbd>
                </button>
              )}
            </div>
          );
        })}
      </nav>

      {/* Active User Card */}
      <div className="p-3 border-t border-white/[0.08]">
        <div className={collapsed ? 'flex items-center justify-between md:flex-col md:gap-2' : 'flex items-center justify-between gap-2'}>
          <div className="flex items-center gap-2.5 min-w-0">
            <div title={`${currentUser?.name || user || 'Operator'} (${account})`} className="w-8 h-8 rounded-lg bg-brand-600/90 text-white font-semibold text-xs flex items-center justify-center shrink-0">
              {(currentUser?.name || user || 'U').charAt(0).toUpperCase()}
            </div>
            <div className={collapsed ? 'min-w-0 md:hidden' : 'min-w-0'}>
              <p className="text-[13px] font-medium text-gray-100 leading-tight truncate">
                {currentUser?.name || user || 'Operator'}
              </p>
              <p className="text-[11px] text-gray-400 truncate mt-0.5">
                {currentUser?.email || (currentUser?.role ? `${currentUser.role.toUpperCase()}` : 'Operator')}
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={logout}
            className="text-xs font-medium text-gray-400 hover:text-red-400 hover:bg-red-950/50 p-1.5 rounded-lg transition-colors shrink-0"
            title="Sign out"
            aria-label="Sign out"
          >
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">
              <path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4" />
              <polyline points="16 17 21 12 16 7" />
              <line x1="21" y1="12" x2="9" y2="12" />
            </svg>
          </button>
        </div>
      </div>
    </aside>
    </>
  );
}
