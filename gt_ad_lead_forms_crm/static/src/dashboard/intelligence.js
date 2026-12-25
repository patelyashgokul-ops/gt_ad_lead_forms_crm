import { Component, onMounted, signal, useProps } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { useSetupAction } from "@web/search/action_hook";
import { standardActionServiceProps } from "@web/webclient/actions/action_plugin";

const defaults = { period: "30", group: "campaign", mode: "cohort" };
const labels = {
    submissions: "Form submissions", imported: "CRM imported", linked: "Duplicates linked",
    deals: "Unique attributed deals", lead: "Unqualified leads", opportunities: "Opportunities",
    open: "Open", won: "Won", lost: "Lost", archived: "Other archived", rate: "Won conversion",
    closed: "Closed win rate", coverage: "Ad ID coverage", known: "With ad ID",
    orders: "Confirmed sales orders", value: "Confirmed Order Value — Untaxed",
    assisted: "Assisted deals", existing: "Existing CRM deals assisted", pending: "Pending review",
    fallback: "Receipt date used", incomplete: "Incomplete source", erased: "Answers erased",
    missing: "Missing rates", review: "Attribution review", connections: "Connected Pages", enabled: "Enabled forms",
    paused: "Paused forms", mapping: "Mapping issues", duplicates: "Duplicate review", webhooks: "Waiting events",
    failures: "Failed acquisitions", received: "Last enquiry · UTC", sync: "Last successful sync · UTC",
    campaign: "Campaign", adset: "Ad set", ad: "Advertisement", team: "Sales team ID", seller: "Salesperson ID",
    platform: "Platform", page: "Page", form: "Lead form", quality: "Attribution", outcome: "CRM outcome",
};
const tips = {
    submissions: "Distinct external enquiries, including those still awaiting processing",
    imported: "Linked imports including retained links after answer erasure",
    linked: "Enquiries explicitly resolved by linking to an existing deal",
    deals: "One CRM lead or opportunity per protected primary enquiry",
    rate: "Won divided by all attributed opportunities", closed: "Won divided by won plus lost",
    won: "Opportunities currently marked won in CRM", coverage: "Primary deals with an ad ID divided by all primary deals",
    orders: "Current confirmed orders, including those awaiting exchange rates",
    value: "Sum of converted untaxed amounts. Open to inspect included orders.",
};

export class Intelligence extends Component {
    static template = "gt_ad_lead_forms_crm.Intelligence";
    props = useProps({ ...standardActionServiceProps });
    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.filters = signal(this.props.state?.filters || defaults);
        this.data = signal(null);
        this.error = signal(false);
        this.busy = signal(false);
        this.version = 0;
        this.labels = labels;
        this.tips = tips;
        this.periods = { today: "Today", 7: "Last 7 days", 30: "Last 30 days", month: "This month",
            last: "Last month", quarter: "This quarter", custom: "Custom dates" };
        this.dimensions = ["platform", "page", "form", "campaign", "adset", "ad", "team", "seller", "quality", "outcome"];
        useSetupAction({ getLocalState: () => ({ filters: this.filters() }) });
        onMounted(() => this.load());
    }

    async load(next = this.filters()) {
        const ticket = ++this.version;
        this.busy.set(true);
        this.error.set(false);
        this.filters.set(next);
        try {
            const result = await this.orm.call("gt.ad.intelligence", "report", [next]);
            if (ticket === this.version) {
                this.data.set(result);
            }
        } catch {
            if (ticket === this.version) {
                this.data.set(null);
                this.error.set(true);
            }
        } finally {
            if (ticket === this.version) {
                this.busy.set(false);
            }
        }
    }

    change(key, value) {
        const next = { ...this.filters(), offset: "0" };
        if (value) {
            next[key] = value;
        } else {
            delete next[key];
        }
        if (key === "mode") {
            delete next.sort;
        }
        if (["page", "campaign", "adset"].includes(key)) {
            for (const child of { page: ["form"], campaign: ["adset", "ad"], adset: ["ad"] }[key]) {
                delete next[child];
            }
        }
        if (key === "period" && value === "custom") {
            this.filters.set({ ...next, start: this.data().start, end: this.data().end });
            return;
        }
        return this.load(next);
    }

    get offset() {
        return Number(this.filters().offset || 0);
    }

    applyDates(event) {
        const bar = event.currentTarget.closest(".filters");
        this.load({ ...this.filters(), start: bar.querySelector("[name=start]").value,
            end: bar.querySelector("[name=end]").value, offset: "0" });
    }

    reset() {
        return this.load(defaults);
    }

    async open(key) {
        const ticket = this.version;
        const action = await this.orm.call("gt.ad.intelligence", "report", [this.filters(), key]);
        if (ticket === this.version) {
            await this.action.doAction(action);
        }
    }

    format(key, value) {
        if (value === null || value === false) {
            return "—";
        }
        if (key === "value") {
            const d = this.data();
            return d.currency + " " + value.toLocaleString(undefined, {
                minimumFractionDigits: d.precision, maximumFractionDigits: d.precision,
            });
        }
        return value.toLocaleString() + (["rate", "closed", "coverage"].includes(key) ? "%" : "");
    }

    get columns() {
        return ["submissions", "deals", "assisted", "won", "rate", "orders", "value", "missing", "review"]
            .filter((key) => key in this.data().metrics);
    }
}
registry.category("actions").add("gt_ad_lead_forms_crm.intelligence", Intelligence);
