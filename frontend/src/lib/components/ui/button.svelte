<script lang="ts">
	import { cn } from '#lib/class-names';
	import type { Snippet } from 'svelte';

	let {
		variant = 'default',
		size = 'default',
		class: klass = '',
		href = '',
		disabled = false,
		type = 'button',
		onclick,
		title = '',
		children
	}: {
		variant?: 'default' | 'outline' | 'ghost' | 'destructive' | 'subtle';
		size?: 'default' | 'sm' | 'lg' | 'icon';
		class?: string;
		href?: string;
		disabled?: boolean;
		type?: 'button' | 'submit';
		onclick?: (e: MouseEvent) => void;
		title?: string;
		children?: Snippet;
	} = $props();

	const variants: Record<string, string> = {
		default: 'bg-primary text-primary-foreground hover:brightness-110',
		outline: 'border border-border bg-transparent hover:bg-muted',
		ghost: 'hover:bg-muted text-muted-foreground hover:text-foreground',
		subtle: 'bg-secondary text-secondary-foreground hover:bg-muted',
		destructive: 'bg-destructive/15 text-destructive border border-destructive/30 hover:bg-destructive/25'
	};
	const sizes: Record<string, string> = {
		default: 'h-9 px-3.5 text-xs',
		sm: 'h-7 px-2.5 text-xs',
		lg: 'h-11 px-5 text-sm',
		icon: 'h-8 w-8'
	};
	const styles = $derived(
		cn(
			'inline-flex items-center justify-center gap-1.5 rounded-md font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand/50 disabled:pointer-events-none disabled:opacity-50',
			variants[variant],
			sizes[size],
			klass
		)
	);
</script>

{#if href}
	<a {href} class={styles} {title}>{@render children?.()}</a>
{:else}
	<button {type} class={styles} {disabled} {title} {onclick}>
		{@render children?.()}
	</button>
{/if}