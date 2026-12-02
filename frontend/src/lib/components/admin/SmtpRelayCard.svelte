<script lang="ts">
	import { onMount } from 'svelte';
	import { api, apiErrorMessage } from '#lib/api';
	import Badge from '#lib/components/ui/badge.svelte';
	import Button from '#lib/components/ui/button.svelte';
	import Card from '#lib/components/ui/card.svelte';
	import Input from '#lib/components/ui/input.svelte';
	import Label from '#lib/components/ui/label.svelte';
	import Select from '#lib/components/ui/select.svelte';
	import { BellRing, Mail } from 'lucide-svelte';

	type SmtpSettings = {
		host: string;
		port: string;
		security: string;
		user: string;
		sender: string;
		has_password: boolean;
		configured: boolean;
	};

	let smtp = $state<SmtpSettings>({
		host: '',
		port: '587',
		security: 'starttls',
		user: '',
		sender: '',
		has_password: false,
		configured: false
	});
	let smtpPassword = $state('');
	let smtpTo = $state('');
	let smtpError = $state('');
	let smtpNotice = $state('');
	let smtpBusy = $state(false);
	let smtpTesting = $state(false);

	async function loadSmtp() {
		try {
			smtp = await api.get('/api/v1/admin/smtp');
		} catch (err) {
			smtpError = apiErrorMessage(err);
		}
	}

	async function saveSmtp() {
		smtpBusy = true;
		smtpError = '';
		smtpNotice = '';
		try {
			const payload = {
				host: smtp.host,
				port: Number(smtp.port) || 587,
				security: smtp.security,
				user: smtp.user,
				sender: smtp.sender,
				password: smtpPassword === '' ? null : smtpPassword
			};
			smtp = await api.put('/api/v1/admin/smtp', payload);
			smtpPassword = '';
			smtpNotice = 'Saved.';
		} catch (err) {
			smtpError = apiErrorMessage(err);
		} finally {
			smtpBusy = false;
		}
	}

	async function testSmtp() {
		if (!smtpTo.trim()) return;
		smtpTesting = true;
		smtpError = '';
		smtpNotice = '';
		try {
			await api.post('/api/v1/admin/smtp/test', { to: smtpTo.trim() });
			smtpNotice = `Test email sent to ${smtpTo.trim()}.`;
		} catch (err) {
			smtpError = apiErrorMessage(err);
		} finally {
			smtpTesting = false;
		}
	}

	onMount(loadSmtp);
</script>

<Card
	title="Email (SMTP)"
	description="One relay for every email channel. The password is stored on this host and never returned by the API."
>
	<div class="grid gap-3 sm:grid-cols-2">
		<div>
			<Label for="smtp-host">Host</Label>
			<Input id="smtp-host" bind:value={smtp.host} placeholder="smtp.example.org" />
		</div>
		<div class="grid grid-cols-2 gap-3">
			<div>
				<Label for="smtp-port">Port</Label>
				<Input id="smtp-port" type="number" bind:value={smtp.port} />
			</div>
			<div>
				<Label for="smtp-security">Security</Label>
				<Select id="smtp-security" bind:value={smtp.security}>
					<option value="starttls">STARTTLS</option>
					<option value="ssl">SSL</option>
					<option value="none">None</option>
				</Select>
			</div>
		</div>
		<div>
			<Label for="smtp-user">Username</Label>
			<Input id="smtp-user" bind:value={smtp.user} placeholder="optional" />
		</div>
		<div>
			<Label for="smtp-password">Password</Label>
			<Input
				id="smtp-password"
				type="password"
				bind:value={smtpPassword}
				placeholder={smtp.has_password ? 'saved — leave blank to keep' : 'SMTP password'}
			/>
		</div>
		<div class="sm:col-span-2">
			<Label for="smtp-sender">From address</Label>
			<Input id="smtp-sender" bind:value={smtp.sender} placeholder="monitor@lab.org" />
		</div>
	</div>
	<div class="mt-3 flex flex-wrap items-center justify-between gap-2">
		{#if smtp.configured}<Badge tone="success">configured</Badge>{:else}<span></span>{/if}
		<Button variant="outline" onclick={saveSmtp} disabled={smtpBusy}>
			<Mail size={13} /> {smtpBusy ? 'Saving…' : 'Save SMTP'}
		</Button>
	</div>
	<hr class="my-4 border-border/60" />
	<form
		class="flex flex-wrap items-end gap-2"
		onsubmit={(event) => {
			event.preventDefault();
			testSmtp();
		}}
	>
		<div class="min-w-0 flex-1">
			<Label for="smtp-to">Send a test email to</Label>
			<Input id="smtp-to" bind:value={smtpTo} placeholder="you@lab.org" />
		</div>
		<Button type="submit" variant="outline" disabled={smtpTesting || !smtpTo.trim()}>
			<BellRing size={13} /> {smtpTesting ? 'Sending…' : 'Test email'}
		</Button>
	</form>
	{#if smtpError}<p class="mt-2 text-xs text-destructive">{smtpError}</p>{/if}
	{#if smtpNotice}<p class="mt-2 text-xs text-success">{smtpNotice}</p>{/if}
</Card>
