<script lang="ts">
	import { cn } from '#lib/class-names';
	import type { Snippet } from 'svelte';

	let {
		tone = 'muted',
		class: klass = '',
		children
	}: {
		tone?: 'muted' | 'success' | 'warning' | 'danger' | 'info' | 'primary';
		class?: string;
		children?: Snippet;
	} = $props();

	const tones: Record<string, string> = {
		muted: 'bg-muted text-muted-foreground border-border',
		success: 'bg-success/10 text-success border-success/25',
		warning: 'bg-warning/10 text-warning border-warning/25',
		danger: 'bg-destructive/10 text-destructive border-destructive/25',
		info: 'bg-secondary text-secondary-foreground border-border',
		primary: 'bg-brand/10 text-brand border-brand/25'
	};
</script>

<span
	class={cn(
		'inline-flex items-center gap-1 rounded-md border px-2 py-0.5 text-[11px] font-medium leading-4',
		tones[tone],
		klass
	)}
>
	{@render children?.()}
</span>