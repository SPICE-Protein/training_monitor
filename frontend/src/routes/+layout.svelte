<script lang="ts">
	import '../app.css';
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import AppShell from '#lib/components/AppShell.svelte';
	import { session } from '#lib/session.svelte';
	import type { Snippet } from 'svelte';

	let { children }: { children?: Snippet } = $props();

	const bare = $derived(
		page.url.pathname.startsWith('/login') ||
			page.url.pathname.startsWith('/register') ||
			page.url.pathname.startsWith('/wall') ||
			page.url.pathname.startsWith('/r/')
	);

	$effect(() => {
		if (bare) return;
		session.load().then(() => {
			if (!session.user) {
				goto(`/login?next=${encodeURIComponent(page.url.pathname)}`, { replaceState: true });
			}
		});
	});
</script>

{#if bare}
	{@render children?.()}
{:else if session.user}
	<AppShell>{@render children?.()}</AppShell>
{:else}
	<div class="grid h-screen place-items-center text-sm text-muted-foreground">Loading…</div>
{/if}