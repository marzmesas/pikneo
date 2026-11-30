import Foundation
import Security

/// `scheme://host:port`, default port filled in, host lowercased, IPv6 bracketed.
enum Origin {
    static func key(_ url: URL) -> String? {
        guard let scheme = url.scheme?.lowercased(), scheme == "http" || scheme == "https",
              let host = url.host?.lowercased(), !host.isEmpty else { return nil }
        let port = url.port ?? (scheme == "https" ? 443 : 80)
        return "\(scheme)://\(host.contains(":") ? "[\(host)]" : host):\(port)"
    }
}

/// The two Keychain calls, so the migration can be tested without the Keychain.
protocol TokenStore {
    func token(account: String) -> String?
    @discardableResult func setToken(_ token: String?, account: String) -> Bool
}

struct SystemKeychain: TokenStore {
    func token(account: String) -> String? { KeychainStore.token(account: account) }
    func setToken(_ token: String?, account: String) -> Bool {
        KeychainStore.setToken(token, account: account)
    }
}

/// Reads the token for `url`'s origin. If there is none, adopts the pre-origin
/// entry that was keyed by host only: moved (stored under the origin, old key
/// deleted) when the port is 8787 or the origin is `legacyOrigin`, the one the
/// old entry was used with; otherwise left alone. The old key is gone after the
/// first move, so no later origin on the host can get it.
func loadToken(for url: URL, legacyOrigin: String?, store: TokenStore) -> String? {
    guard let origin = Origin.key(url) else { return nil }
    if let token = store.token(account: origin) { return token }
    guard let host = url.host, url.port == 8787 || origin == legacyOrigin,
          let old = store.token(account: host) else { return nil }
    if store.setToken(old, account: origin) { store.setToken(nil, account: host) }
    return old
}

/// The token lives here and nowhere else — never in UserDefaults, never in a
/// plist, never logged. Keyed by origin (see `Origin`) so a token is never
/// offered to another service on the same host.
enum KeychainStore {
    // Still the name from before the rename to Pikneo, like the bundle
    // identifier: changing it would orphan every token already stored.
    private static let service = "com.marzmesas.powermon"

    private static func query(account: String) -> [String: Any] {
        [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
        ]
    }

    static func token(account: String) -> String? {
        var query = query(account: account)
        query[kSecReturnData as String] = true
        query[kSecMatchLimit as String] = kSecMatchLimitOne

        var result: CFTypeRef?
        guard SecItemCopyMatching(query as CFDictionary, &result) == errSecSuccess,
              let data = result as? Data
        else { return nil }
        return String(data: data, encoding: .utf8)
    }

    @discardableResult
    static func setToken(_ token: String?, account: String) -> Bool {
        let query = query(account: account)

        guard let token, !token.isEmpty else {
            let status = SecItemDelete(query as CFDictionary)
            return status == errSecSuccess || status == errSecItemNotFound
        }

        let data = Data(token.utf8)
        let update = [kSecValueData as String: data] as CFDictionary
        let status = SecItemUpdate(query as CFDictionary, update)
        if status == errSecItemNotFound {
            var insert = query
            insert[kSecValueData as String] = data
            return SecItemAdd(insert as CFDictionary, nil) == errSecSuccess
        }
        return status == errSecSuccess
    }
}
