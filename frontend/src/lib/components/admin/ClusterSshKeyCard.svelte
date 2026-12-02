<script lang="ts">
	import { onMount } from 'svelte';
	import { api, apiErrorMessage } from '#lib/api';
	import Badge from '#lib/components/ui/badge.svelte';
	import Button from '#lib/components/ui/button.svelte';
	import Card from '#lib/components/ui/card.svelte';
	import Input from '#lib/components/ui/input.svelte';
	import Label from '#lib/components/ui/label.svelte';
	import Textarea from '#lib/components/ui/textarea.svelte';
	import {
		Check, Copy, Download, KeyRound, RefreshCw, Upload
	} from 'lucide-svelte';

	let sshKey = $state('');
	let sshPath = $state('');
	let sshOrigin = $state('generated');
	let sshError = $state('');
	let sshNotice = $state('');
	let rotating = $state(false);
	let keyCopied = $state(false);
	let testHost = $state('');
	let testResult = $state('');
	let testing = $state(false);
	let exchangeHost = $state('');
	let exchangePath = $state('~/.ssh/id_ed25519');
	let exchangeIdentity = $state('');
	let exchangePassword = $state('');
	let exchangeResult = $state('');
	let exchanging = $state('');
	let importPrivate = $state('');
	let importPublic = $state('');
	let importing = $state(false);

	async function loadKey() {
		try {
			const out = await api.get<{ public_key: string; path: string; origin: string }>(
				'/api/v1/admin/ssh'
			);
			sshKey = out.public_key;
			sshPath = out.path;
			sshOrigin = out.origin;
		} catch (err) {
			sshError = apiErrorMessage(err);
		}
	}

	async function copyKey() {
		keyCopied = await navigator.clipboard
			.writeText(sshKey)
			.then(() => true)
			.catch(() => false);
		setTimeout(() => (keyCopied = false), 1200);
	}

	async function rotateKey() {
		if (!confirm('Rotate the monitor key? Login nodes that know the old key stop accepting it.')) return;
		rotating = true;
		sshError = '';
		sshNotice = '';
		try {
			const out = await api.post<{ public_key: string; origin: string }>(
				'/api/v1/admin/ssh/rotate',
				{}
			);
			sshKey = out.public_key;
			sshOrigin = out.origin;
			sshNotice = 'New key generated. Install the public key on every login node again.';
		} catch (err) {
			sshError = apiErrorMessage(err);
		} finally {
			rotating = false;
		}
	}

	async function testLogin() {
		if (!testHost.trim()) return;
		testing = true;
		testResult = '';
		try {
			const out = await api.post<{ ok: boolean; detail: string }>('/api/v1/admin/ssh/test', {
				host: testHost.trim()
			});
			testResult = `${out.ok ? 'OK' : 'Failed'}: ${out.detail}`;
		} catch (err) {
			testResult = apiErrorMessage(err);
		} finally {
			testing = false;
		}
	}

	async function installKey() {
		if (!exchangeHost.trim()) return;
		exchanging = 'install';
		sshError = '';
		sshNotice = '';
		exchangeResult = '';
		try {
			const out = await api.post<{ ok: boolean; detail: string }>('/api/v1/admin/ssh/install', {
				host: exchangeHost.trim(),
				identity: exchangeIdentity,
				password: exchangePassword
			});
			exchangeResult = out.detail;
			if (out.ok) {
				sshNotice = 'The monitor can now log in to this host with its own key.';
				await loadKey();
			}
		} catch (err) {
			sshError = apiErrorMessage(err);
		} finally {
			exchanging = '';
		}
	}

	async function fetchKey() {
		if (!exchangeHost.trim()) return;
		exchanging = 'fetch';
		sshError = '';
		sshNotice = '';
		exchangeResult = '';
		try {
			const out = await api.post<{ ok: boolean; detail: string }>('/api/v1/admin/ssh/fetch', {
				host: exchangeHost.trim(),
				remote_path: exchangePath.trim() || '~/.ssh/id_ed25519',
				identity: exchangeIdentity,
				password: exchangePassword
			});
			exchangeResult = out.detail;
			if (out.ok) {
				sshNotice = 'Imported the login node key. The monitor now signs in with it.';
				exchangeIdentity = '';
				exchangePassword = '';
				await loadKey();
			}
		} catch (err) {
			sshError = apiErrorMessage(err);
		} finally {
			exchanging = '';
		}
	}

	async function importKey() {
		if (!importPrivate.trim()) {
			sshError = 'Paste the private key first.';
			return;
		}
		importing = true;
		sshError = '';
		sshNotice = '';
		try {
			const out = await api.post<{ public_key: string }>('/api/v1/admin/ssh/import', {
				private_key: importPrivate,
				public_key: importPublic
			});
			sshKey = out.public_key;
			sshOrigin = 'imported';
			importPrivate = '';
			importPublic = '';
			sshNotice = 'Stored the pasted key. Install its public half on every login node that must accept it.';
		} catch (err) {
			sshError = apiErrorMessage(err);
		} finally {
			importing = false;
		}
	}

	onMount(loadKey);
</script>

<Card
	title="Cluster SSH key"
	description="Slurm projects reach their login node with this key instead of your personal one. Either install the monitor key on the login node, or import the key that was generated there."
>
	<div class="mb-2 flex flex-wrap items-center gap-2">
		<Badge tone={sshOrigin === 'imported' ? 'info' : 'muted'}>
			{sshOrigin === 'imported' ? 'Imported from a cluster' : 'Generated here'}
		</Badge>
		<span class="font-mono text-[10px] text-muted-foreground">{sshPath}</span>
	</div>
	<pre class="overflow-x-auto whitespace-pre-wrap break-all rounded-md border border-border bg-background p-3 font-mono text-[10px] leading-relaxed">{sshKey || 'Generating…'}</pre>
	<div class="mt-3 flex flex-wrap items-center gap-2">
		<Button variant="outline" onclick={copyKey} disabled={!sshKey}>
			{#if keyCopied}<Check size={13} /> Copied{:else}<Copy size={13} /> Copy public key{/if}
		</Button>
		<Button variant="outline" onclick={rotateKey} disabled={rotating}>
			<RefreshCw size={13} /> {rotating ? 'Rotating…' : 'Rotate'}
		</Button>
	</div>
	<hr class="my-4 border-border/60" />
	<p class="text-xs font-medium">Exchange with a login node</p>
	<p class="mt-1 text-[11px] text-muted-foreground">
		The one-off key and password are only used for this request. Leave them blank when the
		monitor key already works on the host.
	</p>
	<div class="mt-3 grid gap-3 sm:grid-cols-2">
		<div class="min-w-0">
			<Label for="ssh-exchange-host">Login node</Label>
			<Input id="ssh-exchange-host" bind:value={exchangeHost} placeholder="user@cluster-login" />
		</div>
		<div class="min-w-0">
			<Label for="ssh-exchange-path">Remote private key (fetch only)</Label>
			<Input id="ssh-exchange-path" bind:value={exchangePath} placeholder="~/.ssh/id_ed25519" />
		</div>
		<div class="min-w-0">
			<Label for="ssh-exchange-identity">One-off private key</Label>
			<Textarea
				id="ssh-exchange-identity"
				bind:value={exchangeIdentity}
				rows={3}
				class="font-mono text-[10px]"
				placeholder="-----BEGIN OPENSSH PRIVATE KEY-----"
			/>
		</div>
		<div class="min-w-0">
			<Label for="ssh-exchange-password">Password</Label>
			<Input
				id="ssh-exchange-password"
				type="password"
				bind:value={exchangePassword}
				placeholder="optional"
			/>
		</div>
	</div>
	<div class="mt-3 flex flex-wrap items-center gap-2">
		<Button
			variant="outline"
			onclick={installKey}
			disabled={!exchangeHost.trim() || !!exchanging}
		>
			<Upload size={13} />
			{exchanging === 'install' ? 'Installing…' : 'Install monitor key'}
		</Button>
		<Button
			variant="outline"
			onclick={fetchKey}
			disabled={!exchangeHost.trim() || !!exchanging}
		>
			<Download size={13} />
			{exchanging === 'fetch' ? 'Fetching…' : 'Fetch private key'}
		</Button>
	</div>
	{#if exchangeResult}
		<p class="mt-2 whitespace-pre-wrap text-[11px] text-muted-foreground">{exchangeResult}</p>
	{/if}
	<hr class="my-4 border-border/60" />
	<p class="text-xs font-medium">Import a pasted key</p>
	<div class="mt-2 grid gap-3">
		<Textarea
			bind:value={importPrivate}
			rows={4}
			class="font-mono text-[10px]"
			placeholder="-----BEGIN OPENSSH PRIVATE KEY-----"
		/>
		<Input bind:value={importPublic} placeholder="Public key (optional, used to check the pair)" />
		<div>
			<Button onclick={importKey} disabled={importing || !importPrivate.trim()}>
				<KeyRound size={13} /> {importing ? 'Importing…' : 'Use this key'}
			</Button>
		</div>
	</div>
	<hr class="my-4 border-border/60" />
	<form
		class="flex flex-wrap items-end gap-2"
		onsubmit={(event) => {
			event.preventDefault();
			testLogin();
		}}
	>
		<div class="min-w-0 flex-1">
			<Label for="ssh-host">Test a login node</Label>
			<Input id="ssh-host" bind:value={testHost} placeholder="user@cluster-login" />
		</div>
		<Button type="submit" variant="outline" disabled={testing || !testHost.trim()}>
			<KeyRound size={13} /> {testing ? 'Trying…' : 'Test login'}
		</Button>
	</form>
	{#if testResult}
		<p class="mt-2 whitespace-pre-wrap text-[11px] {testResult.startsWith('OK') ? 'text-success' : 'text-destructive'}">{testResult}</p>
	{/if}
	{#if sshError}<p class="mt-2 text-xs text-destructive">{sshError}</p>{/if}
	{#if sshNotice}<p class="mt-2 text-xs text-success">{sshNotice}</p>{/if}
</Card>
