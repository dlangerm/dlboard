// What a page's scripts find on `window`, for `tsc` to check the scripts that opt in (`// @ts-check`) against. Only a
// type, outside the package: nothing here is served or shipped. A script that puts something on `window` for others says
// what it is here.

/** What a clientside callback returns for an output it leaves as it is. */
interface DashNoUpdate {
    readonly __brand: "DashNoUpdate";
}

/** A query param's value as a script writes it: `null`, `undefined` or `""` means none (its default). */
type UrlParamValue = string | number | null | undefined;

interface Window {
    /** Dash's own: what a clientside callback's body reads. */
    dash_clientside: {
        no_update: DashNoUpdate;
    };

    /** How a page's scripts write its address (`serve/url.js`). */
    dlUrl: {
        /**
         * Mirror `params` into the address: each with a value set, each without one removed, every other left alone.
         * By `replaceState`, unless `push` makes the change a step back of its own.
         */
        write(params: Record<string, UrlParamValue>, options?: { push?: boolean }): void;
        /** Go to `address` the way an in-app link does. */
        go(address: string | URL): void;
    };
}
