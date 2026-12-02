<script lang="ts">
	import { onMount } from 'svelte';
	import { api, apiErrorMessage } from '#lib/api';
	import Badge from '#lib/components/ui/badge.svelte';
	import Button from '#lib/components/ui/button.svelte';
	import Card from '#lib/components/ui/card.svelte';
	import Dialog from '#lib/components/ui/dialog.svelte';
	import Input from '#lib/components/ui/input.svelte';
	import Label from '#lib/components/ui/label.svelte';
	import type { Invite } from '#lib/types';
	import { ago } from '#lib/format';
	import { Check, Copy, Plus, Trash2 } from 'lucide-svelte';

	let invites = $state<Invite[]>([]);
	let error = $state('');
	let busy = $state(false);
	let inviteEmail = $state('');
	let inviteNote = $state('');
	let ttlDays = $state('7');
	let createdCode = $state('');
	let createdEmail = $state('');
	let open = $state(false);
	let copied = $state(false);

	const tones: Record<Invite['status'], 'warning' | 'success' | 'muted' | 'danger'> = {
		pending: 'warning',
		used: 'success',
		expired: 'muted',
		revoked: 'danger'
	};

	async function loadInvites() {
		try {
			const out = await api.get<{ invites: Invite[] }>('/api/v1/admin/invites');
			invites = out.invites;
		} catch (err) {
			error = apiErrorMessage(err);
		}
	}

	async function create() {
		busy = true;
		error = '';
		try {
			const out = await api.post<{ id: string; code: string }>('/api/v1/admin/invites', {
				email: inviteEmail.trim() || null,
				note: inviteNote.trim(),
				ttl_days: ttlDays === '' ? 0 : Number(ttlDays)
			});
			createdCode = out.code;
			createdEmail = inviteEmail.trim();
			open = true;
			inviteEmail = '';
			inviteNote = '';
			await loadInvites();
		} catch (err) {
			error = apiErrorMessage(err);
		} finally {
			busy = false;
		}
	}

	async function revoke(id: string) {
		try {
			await api.del(`/api/v1/admin/invites/${id}`);
			await loadInvites();
		} catch (err) {
			error = apiErrorMessage(err);
		}
	}

	async function copy() {
		copied = await navigator.clipboard
			.writeText(createdCode)
			.then(() => true)
			.catch(() => false);
		setTimeout(() => (copied = false), 1200);
	}

	function expiry(invite: Invite) {
		if (!invite.expires_at) return 'never expires';
		const left = invite.expires_at - Date.now() / 1000;
		return left <= 0 ? 'expired' : `expires in ${Math.ceil(left / 86400)}d`;
	}

	onMount(loadInvites);
</script>

{#if error}
	<p class="rounded-md border border-destructive/30 bg-destructive/10 px-3 py-2 text-xs text-destructive">{error}</p>
{/if}

<Card title="Invite someone" description="The code is shown once; only its hash and prefix are stored.">
	<div class="grid gap-3 sm:grid-cols-3">
		<div>
			<Label for="iemail">Email (optional)</Label>
			<Input id="iemail" type="email" bind:value={inviteEmail} placeholder="bound to one address" />
		</div>
		<div>
			<Label for="inote">Note (optional)</Label>
			<Input id="inote" bind:value={inviteNote} placeholder="who is this for" />
		</div>
		<div>
			<Label for="ittl">Expires in (days, 0 = never)</Label>
			<Input id="ittl" type="number" bind:value={ttlDays} />
		</div>
	</div>
	<div class="mt-3 flex justify-end">
		<Button onclick={create} disabled={busy}><Plus size={14} /> Create invite</Button>
	</div>
</Card>

<Card title={`Invitations (${invites.length})`} padded={false}>
	<div class="divide-y divide-border/50">
		{#each invites as invite (invite.id)}
			<div class="flex items-start justify-between gap-3 px-4 py-2.5">
				<div class="min-w-0">
					<div class="flex flex-wrap items-center gap-2">
						<p class="font-mono text-[11px]">spice_inv_{invite.prefix}…</p>
						<Badge tone={tones[invite.status]}>{invite.status}</Badge>
						{#if invite.email}<Badge tone="info">{invite.email}</Badge>{/if}
					</div>
					<p class="mt-0.5 text-[10px] text-muted-foreground">
						{invite.note ? `${invite.note} · ` : ''}issued by {invite.created_by_email ?? '—'} {ago(invite.created_at)} · {expiry(invite)}
						{#if invite.used_by_email} · used by {invite.used_by_email}{/if}
					</p>
				</div>
				{#if invite.status === 'pending'}
					<Button variant="ghost" size="icon" onclick={() => revoke(invite.id)} title="Revoke">
						<Trash2 size={13} />
					</Button>
				{/if}
			</div>
		{:else}
			<p class="px-4 py-6 text-xs text-muted-foreground">No invitations yet.</p>
		{/each}
	</div>
</Card>

<Dialog
	bind:open={open}
	title="Copy this invite code now"
	description={createdEmail
		? `Bound to ${createdEmail}. It cannot be shown again.`
		: 'It cannot be shown again. Send it to one person.'}
>
	<pre class="overflow-x-auto rounded-md border border-border bg-background p-3 font-mono text-[11px]">{createdCode}</pre>
	<p class="mt-2 text-[10px] text-muted-foreground">
		The recipient opens <code class="font-mono">/register</code> and enters this code.
	</p>
	<div class="mt-3 flex justify-end gap-2">
		<Button variant="outline" onclick={copy}>
			{#if copied}<Check size={13} /> Copied{:else}<Copy size={13} /> Copy{/if}
		</Button>
		<Button onclick={() => (open = false)}>Done</Button>
	</div>
</Dialog>
