import { api } from './api';
import type { Org } from './types';

/**
 * The organisations this account can see. The sidebar shows the first one as
 * the lab name; Settings → Admin renames it. Both read this list so a rename
 * appears in the sidebar without a reload.
 */
class Labs {
	orgs = $state<Org[]>([]);
	ready = $state(false);
	private pending: Promise<void> | null = null;

	load(force = false): Promise<void> {
		if (!force && this.ready) return Promise.resolve();
		if (!force && this.pending) return this.pending;
		this.pending = api
			.get<{ orgs: Org[] }>('/api/v1/orgs')
			.then((out) => {
				this.orgs = out.orgs;
			})
			.catch(() => {
				this.orgs = [];
			})
			.finally(() => {
				this.ready = true;
				this.pending = null;
			});
		return this.pending;
	}

	set(org: Org) {
		this.orgs = this.orgs.map((item) => (item.id === org.id ? { ...item, ...org } : item));
	}
}

export const labs = new Labs();