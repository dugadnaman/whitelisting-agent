'use client';

import { useRef, useState } from 'react';
import { usePathname } from 'next/navigation';
import { useApp } from '@/lib/context';
import type { Channel } from '@/lib/api';
import { destinationAccountLabel, destinationChannels, destinationLabel } from '@/lib/destination';

const CHANNEL_NAMES: Record<Channel, string> = { whatsapp: 'WhatsApp', rcs: 'RCS', sms: 'SMS' };

export default function DestinationSwitcher({ collapsed = false }: { collapsed?: boolean }) {
  const { account, channel, accounts, currentUser, getAccountLabel, setDestination } = useApp();
  const pathname = usePathname();
  const campaignPage = pathname === '/apparel/campaigns' && account === 'apparel';
  const attributionPage = pathname === '/apparel/attribution' && account === 'apparel';
  const dialog = useRef<HTMLDialogElement>(null);
  const [nextAccount, setNextAccount] = useState(account);
  const [nextChannel, setNextChannel] = useState<Channel>(channel);
  const [message, setMessage] = useState('');
  const label = campaignPage
    ? 'Apparel · WhatsApp drafts'
    : attributionPage
      ? 'Apparel · Attribution'
      : destinationLabel(account, channel, getAccountLabel(account));
  const accountName = destinationAccountLabel(account, getAccountLabel(account));
  const primaryName = campaignPage || attributionPage ? 'Apparel' : accountName;
  const subLabel = campaignPage
    ? 'WhatsApp drafts'
    : attributionPage
      ? 'Attribution & reporting'
      : account === 'all'
        ? 'Overview only'
        : CHANNEL_NAMES[channel];
  const eyebrow = campaignPage
    ? 'Campaigns · Draft only'
    : attributionPage
      ? 'Workspace'
      : account === 'all'
        ? 'Overview'
        : 'Destination';
  const dotColor = campaignPage || channel === 'whatsapp'
    ? 'bg-emerald-400'
    : attributionPage || channel === 'rcs'
      ? 'bg-brand-400'
      : channel === 'sms'
        ? 'bg-sky-400'
        : 'bg-gray-400';
  const monogram = account === 'all'
    ? 'ALL'
    : account === 'bajaj'
      ? 'BF'
      : account === 'apparel'
        ? 'AP'
        : account.startsWith('tc') || account === 'tata'
          ? 'TC'
          : account.slice(0, 2).toUpperCase();

  const open = () => {
    setNextAccount(account);
    setNextChannel(channel);
    setMessage('');
    dialog.current?.showModal();
  };

  return (
    <section aria-label="Whitelisting destination" className={collapsed ? 'px-3 pb-3 md:flex md:justify-center' : 'px-3 pb-4'}>
      <button
        type="button"
        onClick={open}
        aria-haspopup="dialog"
        title={`${eyebrow}: ${label} (Click to change)`}
        aria-label={`Change workspace destination (current: ${label})`}
        className={
          collapsed
            ? 'group w-full md:w-10 md:h-10 flex items-center justify-between md:justify-center gap-2 rounded-xl border border-white/[0.1] bg-gradient-to-b from-white/[0.08] to-white/[0.03] px-3 py-2.5 md:p-0 text-left shadow-[inset_0_1px_0_rgba(255,255,255,0.06)] hover:border-white/20 hover:from-white/[0.11] hover:to-white/[0.05] transition-all'
            : 'group w-full flex items-center justify-between gap-2.5 rounded-xl border border-white/[0.1] bg-gradient-to-b from-white/[0.08] to-white/[0.03] px-2.5 py-2 text-left shadow-[inset_0_1px_0_rgba(255,255,255,0.06)] hover:border-white/20 hover:from-white/[0.11] hover:to-white/[0.05] transition-all'
        }
      >
        <div className={collapsed ? 'flex items-center gap-2.5 min-w-0 md:hidden' : 'flex items-center gap-2.5 min-w-0'}>
          <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-brand-500/20 border border-brand-400/25 text-[11px] font-bold tracking-tight text-brand-300">
            {monogram}
          </span>
          <div className="min-w-0">
            <p id="current-destination" aria-live="polite" className="text-[13px] font-semibold text-white leading-tight truncate">{primaryName}</p>
            <p className="mt-0.5 flex items-center gap-1.5 text-[11px] font-medium text-gray-300 truncate">
              <span aria-hidden="true" className={`h-1.5 w-1.5 rounded-full shrink-0 ${dotColor}`} />
              <span className="truncate">{subLabel}</span>
            </p>
          </div>
        </div>
        {collapsed && (
          <span className="hidden md:inline-flex text-[11px] font-bold tracking-tight text-brand-300">{monogram}</span>
        )}
        <svg aria-hidden="true" className={collapsed ? 'h-4 w-4 shrink-0 text-gray-400 group-hover:text-gray-200 transition-colors md:hidden' : 'h-4 w-4 shrink-0 text-gray-400 group-hover:text-gray-200 transition-colors'} viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.5">
          <path strokeLinecap="round" strokeLinejoin="round" d="M7 8l3-3 3 3M7 12l3 3 3-3" />
        </svg>
      </button>

      <dialog ref={dialog} aria-labelledby="destination-dialog-title" onClick={(event) => { if (event.target === event.currentTarget) dialog.current?.close(); }} className="m-auto w-[calc(100%-2rem)] max-w-lg rounded-2xl border border-gray-200 bg-white p-0 text-gray-900 shadow-xl backdrop:bg-black/40">
        <form className="p-5 sm:p-6 space-y-5" onSubmit={(event) => {
          event.preventDefault();
          if (setDestination(nextAccount, nextChannel)) dialog.current?.close();
          else setMessage('Destination unchanged. Your current work has been kept.');
        }}>
          <div>
            <h2 id="destination-dialog-title" className="text-xl font-medium">Choose a destination</h2>
            <p className="mt-1 text-sm text-gray-500">Choose the account and channel together. Nothing is submitted by changing this selection.</p>
            {campaignPage && <p className="mt-1 text-sm text-brand-700">WhatsApp drafting is independent of the template-whitelisting channel below. Changing this destination does not publish or send campaigns.</p>}
          </div>
          <div>
            <label htmlFor="destination-account" className="mb-1 block text-sm font-medium">Account / sub-account</label>
            <select id="destination-account" required value={nextAccount} onChange={(event) => {
              const selected = event.target.value;
              setNextAccount(selected);
              const channels = destinationChannels(selected, accounts);
              if (!channels.includes(nextChannel)) setNextChannel(channels[0]);
              setMessage('');
            }} className="w-full rounded-lg border border-gray-300 bg-white p-2.5 text-sm">
              <option value="" disabled>Choose an account</option>
              {accounts.map((item) => <option key={item.id} value={item.id}>{destinationAccountLabel(item.id, item.name)}</option>)}
              {currentUser?.role === 'superadmin' && <option value="all">All accounts (overview only)</option>}
            </select>
          </div>
          {nextAccount !== 'all' && <div>
            <label htmlFor="destination-channel" className="mb-1 block text-sm font-medium">Channel</label>
            <select id="destination-channel" value={nextChannel} onChange={(event) => { setNextChannel(event.target.value as Channel); setMessage(''); }} className="w-full rounded-lg border border-gray-300 bg-white p-2.5 text-sm" disabled={destinationChannels(nextAccount, accounts).length === 1}>
              {destinationChannels(nextAccount, accounts).map((item) => <option key={item} value={item}>{CHANNEL_NAMES[item]}</option>)}
            </select>
            {nextAccount === 'apparel' && <p className="mt-1 text-xs text-gray-500">Apparel supports RCS only.</p>}
            {nextAccount === 'tata' && <p className="mt-1 text-xs text-gray-500">Tata Capital uses VILPOWER SMS DLT only. WhatsApp and RCS remain on their separate sub-accounts.</p>}
          </div>}
          <div className="rounded-lg border border-gray-200 bg-gray-50 p-3 text-sm">
            <p className="font-medium text-gray-900">{destinationLabel(nextAccount, nextChannel, getAccountLabel(nextAccount))}</p>
            <p className="mt-1 text-gray-600">{nextAccount === 'all' ? 'Overview only. Choose one account before whitelisting or connecting a session.' : `Used for ${nextAccount === 'tata' && nextChannel === 'sms' ? 'VILPOWER SMS DLT' : 'Karix'} template previews, whitelisting and connections in Settings. Existing submissions are never moved.`}</p>
          </div>
          {message && <p role="status" className="text-sm text-amber-800">{message}</p>}
          <div className="flex justify-end gap-2">
            <button type="button" onClick={() => dialog.current?.close()} className="rounded-lg border border-gray-300 px-4 py-2 text-sm font-medium">Cancel</button>
            <button type="submit" disabled={!nextAccount || (nextAccount !== 'all' && !accounts.some((item) => item.id === nextAccount))} className="rounded-lg bg-brand-600 px-4 py-2 text-sm font-medium text-white hover:bg-brand-700 disabled:opacity-50">Use this destination</button>
          </div>
        </form>
      </dialog>
    </section>
  );
}
