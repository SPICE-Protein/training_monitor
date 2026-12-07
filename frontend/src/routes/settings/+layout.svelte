<script lang="ts">
	import { page } from '$app/state';
	import { Cpu, KeyRound, ShieldCheck, UserRound } from 'lucide-svelte';
	import { session } from '#lib/session.svelte';
	import type { Snippet } from 'svelte';

	let { children }: { children?: Snippet } = $props();

	// Everyone sees their own account and tokens; the admin section appears
	// only for administrators, and the server enforces the same rule.
	const items = $derived([
		{ href: '/settings', label: 'Account', icon: UserRound },
		{ href: '/settings/tokens', label: 'API tokens', icon: KeyRound },
		...(session.user?.is_admin
			? [
					{ href: '/settings/compute', label: 'Compute', icon: Cpu },
					{ href: '/settings/admin', label: 'Admin', icon: ShieldCheck }
				]
			: [])
	]);

	const here = $derived(page.url.pathname.replace(/\/$/, '') || '/');
	const active = (href: string) => (href === '/settings' ? here === '/settings' : here.startsWith(href));
</script>

<div class="mx-auto w-full max-w-4xl px-3 py-4 sm:px-6 sm:py-6">
	<header class="mb-5">
		<h1 class="text-xl font-semibold tracking-tight">Settings</h1>
		<p class="mt-1 text-xs text-muted-foreground">
			Your account and the credentials scripts use to reach this dashboard.
		</p>
	</header>

	<div class="flex flex-col gap-6 md:flex-row">
		<nav class="flex shrink-0 gap-1 md:w-40 md:flex-col" aria-label="Settings sections">
			{#each items as item (item.href)}
				{@const Icon = item.icon}
				<a
					href={item.href}
					aria-current={active(item.href) ? 'page' : undefined}
					class="flex items-center gap-2 rounded-md px-2 py-1.5 text-xs transition-colors {active(item.href)
						? 'bg-muted text-foreground'
						: 'text-muted-foreground hover:bg-muted/50 hover:text-foreground'}"
				>
					<Icon size={13} />
					{item.label}
				</a>
			{/each}
		</nav>
		<div class="min-w-0 flex-1">
			{@render children?.()}
		</div>
	</div>
</div>