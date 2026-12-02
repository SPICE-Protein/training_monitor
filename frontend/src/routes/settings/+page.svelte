<script lang="ts">
	import { goto } from '$app/navigation';
	import { api, apiErrorMessage } from '#lib/api';
	import { session } from '#lib/session.svelte';
	import Badge from '#lib/components/ui/badge.svelte';
	import Button from '#lib/components/ui/button.svelte';
	import Card from '#lib/components/ui/card.svelte';
	import Input from '#lib/components/ui/input.svelte';
	import Label from '#lib/components/ui/label.svelte';
	import type { User } from '#lib/types';
	import { ago } from '#lib/format';
	import { LogOut } from 'lucide-svelte';

	let name = $state(session.user?.name ?? '');
	let email = $state(session.user?.email ?? '');
	let currentForEmail = $state('');
	let profileError = $state('');
	let profileNotice = $state('');
	let savingProfile = $state(false);

	let currentForPassword = $state('');
	let newPassword = $state('');
	let passwordError = $state('');
	let passwordNotice = $state('');
	let savingPassword = $state(false);

	const emailChanged = $derived(
		email.trim().toLowerCase() !== (session.user?.email ?? '')
	);

	async function saveProfile(e: SubmitEvent) {
		e.preventDefault();
		savingProfile = true;
		profileError = '';
		profileNotice = '';
		try {
			const out = await api.patch<{ user: User }>('/api/v1/auth/me', {
				name,
				email,
				current_password: emailChanged ? currentForEmail : undefined
			});
			session.set({ ...session.user!, ...out.user });
			email = out.user.email;
			currentForEmail = '';
			profileNotice = 'Saved.';
		} catch (err) {
			profileError = apiErrorMessage(err);
		} finally {
			savingProfile = false;
		}
	}

	async function savePassword(e: SubmitEvent) {
		e.preventDefault();
		savingPassword = true;
		passwordError = '';
		passwordNotice = '';
		try {
			await api.patch('/api/v1/auth/me', {
				current_password: currentForPassword,
				new_password: newPassword
			});
			currentForPassword = '';
			newPassword = '';
			passwordNotice = 'Password updated. Other devices were signed out.';
		} catch (err) {
			passwordError = apiErrorMessage(err);
		} finally {
			savingPassword = false;
		}
	}

	async function signOut() {
		await api.post('/api/v1/auth/logout').catch(() => {});
		session.clear();
		goto('/login');
	}
</script>

<svelte:head><title>Settings · SPICE Monitor</title></svelte:head>

<div class="space-y-4">
	<header>
		<h2 class="text-sm font-semibold">Account</h2>
		<p class="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted-foreground">
			{#if session.user?.is_admin}<Badge tone="primary">Admin</Badge>{:else}<Badge>Member</Badge>{/if}
			<span>Last sign-in {session.user?.last_login_at ? ago(session.user.last_login_at) : '—'}</span>
		</p>
	</header>

	<Card title="Profile" description="Your name and the address you sign in with.">
		<form onsubmit={saveProfile} class="space-y-3">
			<div class="grid gap-3 sm:grid-cols-2">
				<div>
					<Label for="pname">Name</Label>
					<Input id="pname" bind:value={name} autocomplete="name" required />
				</div>
				<div>
					<Label for="pemail">Email</Label>
					<Input id="pemail" type="email" bind:value={email} autocomplete="username" required />
				</div>
			</div>
			{#if emailChanged}
				<div class="sm:max-w-xs">
					<Label for="pcurrent">Current password</Label>
					<Input id="pcurrent" type="password" bind:value={currentForEmail} autocomplete="current-password" required />
					<p class="mt-1 text-[10px] text-muted-foreground">Changing the address asks for the password you signed in with.</p>
				</div>
			{/if}
			{#if profileError}<p class="text-xs text-destructive">{profileError}</p>{/if}
			{#if profileNotice}<p class="text-xs text-success">{profileNotice}</p>{/if}
			<div class="flex justify-end">
				<Button type="submit" disabled={savingProfile}>{savingProfile ? 'Saving…' : 'Save profile'}</Button>
			</div>
		</form>
	</Card>

	<Card title="Password" description="Changing it signs out every other device, not this one.">
		<form onsubmit={savePassword} class="space-y-3">
			<div class="grid gap-3 sm:grid-cols-2">
				<div>
					<Label for="pold">Current password</Label>
					<Input id="pold" type="password" bind:value={currentForPassword} autocomplete="current-password" required />
				</div>
				<div>
					<Label for="pnew">New password</Label>
					<Input id="pnew" type="password" bind:value={newPassword} autocomplete="new-password" minlength={8} required />
				</div>
			</div>
			{#if passwordError}<p class="text-xs text-destructive">{passwordError}</p>{/if}
			{#if passwordNotice}<p class="text-xs text-success">{passwordNotice}</p>{/if}
			<div class="flex justify-end">
				<Button type="submit" variant="outline" disabled={savingPassword}>{savingPassword ? 'Updating…' : 'Update password'}</Button>
			</div>
		</form>
	</Card>

	<Card title="This browser">
		<div class="flex items-center justify-between gap-4">
			<p class="text-xs text-muted-foreground">Signing out drops the session cookie on this device only.</p>
			<Button variant="outline" onclick={signOut}><LogOut size={13} /> Sign out</Button>
		</div>
	</Card>
</div>