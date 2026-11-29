import XCTest
@testable import Powermon

final class FakeStore: TokenStore {
    var items: [String: String] = [:]
    func token(account: String) -> String? { items[account] }
    func setToken(_ token: String?, account: String) -> Bool {
        items[account] = (token?.isEmpty ?? true) ? nil : token
        return true
    }
}

final class OriginSecurityTests: XCTestCase {
    private func u(_ s: String) -> URL { URL(string: s)! }

    // MARK: redirect decision

    func testRedirectOnlyToIdenticalOrigin() {
        let base = u("http://gpu:8787/api/now")
        XCTAssertTrue(redirectAllowed(from: base, to: u("http://GPU:8787/healthz")))
        XCTAssertFalse(redirectAllowed(from: base, to: u("http://evil:8787/api/now")))
        XCTAssertFalse(redirectAllowed(from: base, to: u("http://gpu:9999/api/now")))
        XCTAssertFalse(redirectAllowed(from: u("https://gpu:8787/"), to: u("http://gpu:8787/")))
        // Decided: even http -> https on the same host is refused.
        XCTAssertFalse(redirectAllowed(from: u("http://gpu/"), to: u("https://gpu/")))
        XCTAssertTrue(redirectAllowed(from: u("http://gpu/"), to: u("http://gpu:80/x")))
    }

    func testRedirectResponseSurfacesAsRedirected() async {
        StubURLProtocol.status = 302
        StubURLProtocol.body = Data()
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [StubURLProtocol.self]
        let client = PowermonClient(baseURL: u("http://gpu:8787"), token: "t",
                                    session: URLSession(configuration: config))
        do {
            _ = try await client.fetchNow()
            XCTFail("expected an error")
        } catch {
            XCTAssertEqual(error as? ClientError, .redirected)
        }
    }

    // MARK: origin key

    func testOriginKey() {
        XCTAssertEqual(Origin.key(u("http://Gpu-Server/x")), "http://gpu-server:80")
        XCTAssertEqual(Origin.key(u("https://gpu")), "https://gpu:443")
        XCTAssertEqual(Origin.key(u("http://gpu:8787")), "http://gpu:8787")
        XCTAssertEqual(Origin.key(u("http://[::1]:8787/")), "http://[::1]:8787")
        XCTAssertEqual(Origin.key(u("http://[fe80::1]")), "http://[fe80::1]:80")
        XCTAssertNil(Origin.key(u("ftp://gpu")))
    }

    // MARK: migration

    func testNewKeyPresentIsUsedAndNothingMigrated() {
        let store = FakeStore()
        store.items = ["http://gpu:8787": "new", "gpu": "old"]
        XCTAssertEqual(loadToken(for: u("http://gpu:8787"), legacyOrigin: nil, store: store), "new")
        XCTAssertEqual(store.items["gpu"], "old")
    }

    func testLegacyMigratedOnceForRecordedOrigin() {
        let store = FakeStore()
        store.items = ["gpu": "old"]
        let url = u("http://gpu:9000")
        XCTAssertEqual(loadToken(for: url, legacyOrigin: "http://gpu:9000", store: store), "old")
        XCTAssertEqual(store.items, ["http://gpu:9000": "old"])
        // A later, different origin on the host gets nothing.
        XCTAssertNil(loadToken(for: u("https://gpu:9000"), legacyOrigin: "http://gpu:9000", store: store))
        XCTAssertNil(loadToken(for: u("http://gpu:8787"), legacyOrigin: "http://gpu:9000", store: store))
    }

    func testLegacyMigratedForDefaultPort8787() {
        let store = FakeStore()
        store.items = ["gpu": "old"]
        XCTAssertEqual(loadToken(for: u("http://gpu:8787"), legacyOrigin: nil, store: store), "old")
        XCTAssertNil(store.items["gpu"])
    }

    func testLegacyNotMigratedForOtherPortOrScheme() {
        let store = FakeStore()
        store.items = ["gpu": "old"]
        XCTAssertNil(loadToken(for: u("http://gpu:9999"), legacyOrigin: "http://gpu:9000", store: store))
        XCTAssertNil(loadToken(for: u("https://gpu"), legacyOrigin: "http://gpu:9000", store: store))
        XCTAssertEqual(store.items, ["gpu": "old"])
    }

    func testPairingToNewOriginNeverGetsAnotherOriginsToken() {
        let defaults = UserDefaults(suiteName: "origin-tests-\(UUID().uuidString)")!
        let store = FakeStore()
        let settings = AppSettings(defaults: defaults, store: store)
        settings.save(urlString: "http://gpu:8787", token: "secret")
        XCTAssertEqual(settings.token, "secret")

        settings.save(urlString: "https://gpu", token: nil)       // pairing link, no token
        XCTAssertNil(settings.token)
        settings.save(urlString: "http://gpu:9000", token: nil)
        XCTAssertNil(settings.token)
        XCTAssertEqual(store.items, ["http://gpu:8787": "secret"])

        settings.save(urlString: "http://GPU:8787", token: nil)   // back to the original origin
        XCTAssertEqual(settings.token, "secret")
    }
}
