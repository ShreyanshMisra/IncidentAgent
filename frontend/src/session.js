import { createContext, useContext } from "react";

/** { health, access, unlock }: what this server can do, and whether the visitor may spend. */
export const SessionContext = createContext({ health: null, access: true, unlock: async () => {} });

export const useSession = () => useContext(SessionContext);
