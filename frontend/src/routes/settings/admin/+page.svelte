<script lang="ts">
	import { goto } from '$app/navigation';
	import { labs } from '#lib/labs.svelte';
	import { session } from '#lib/session.svelte';
	import AccountsCard from '#lib/components/admin/AccountsCard.svelte';
	import AdapterUploadCard from '#lib/components/admin/AdapterUploadCard.svelte';
	import AlertChannelsCard from '#lib/components/admin/AlertChannelsCard.svelte';
	import AuditTrailCard from '#lib/components/admin/AuditTrailCard.svelte';
	import ClusterSshKeyCard from '#lib/components/admin/ClusterSshKeyCard.svelte';
	import InvitationsCard from '#lib/components/admin/InvitationsCard.svelte';
	import LabNameCard from '#lib/components/admin/LabNameCard.svelte';
	import SmtpRelayCard from '#lib/components/admin/SmtpRelayCard.svelte';
	import StorageCard from '#lib/components/admin/StorageCard.svelte';

	$effect(() => {
		if (session.ready && !session.user?.is_admin) {
			goto('/settings', { replaceState: true });
			return;
		}
		labs.load();
	});
</script>

<svelte:head><title>Admin · SPICE Monitor</title></svelte:head>

<div class="space-y-4">
	<header>
		<h2 class="text-sm font-semibold">Admin</h2>
		<p class="mt-1 text-xs text-muted-foreground">
			Accounts are invitation-only. A code registers exactly one person, then it is spent.
		</p>
	</header>

	<LabNameCard />
	<AdapterUploadCard />
	<ClusterSshKeyCard />
	<AlertChannelsCard />
	<SmtpRelayCard />
	<StorageCard />
	<InvitationsCard />
	<AccountsCard />
	<AuditTrailCard />
</div>
