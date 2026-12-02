<script lang="ts">
	import type { Snippet } from 'svelte';
	let { for: htmlFor = '', children }: { for?: string; children?: Snippet } = $props();
</script>

<label for={htmlFor} class="mb-1.5 block text-xs font-medium text-muted-foreground">
	{@render children?.()}
</label>