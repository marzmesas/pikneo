import XCTest
@testable import Pikneo

final class PairingLinkTests: XCTestCase {
    private func parse(_ s: String) -> Result<PairingLink, PairingError> {
        PairingParser.parse(URL(string: s)!)
    }
    private func link(url: String, token: String? = nil) -> String {
        var c = URLComponents(string: "pikneo://pair")!
        c.queryItems = [URLQueryItem(name: "url", value: url)]
            + (token.map { [URLQueryItem(name: "token", value: $0)] } ?? [])
        // URLComponents leaves ":" "/" "=" unescaped in values; escape them fully.
        let allowed = CharacterSet.alphanumerics.union(CharacterSet(charactersIn: "-_.~"))
        let enc = { (v: String) in v.addingPercentEncoding(withAllowedCharacters: allowed)! }
        return "pikneo://pair?url=\(enc(url))" + (token.map { "&token=\(enc($0))" } ?? "")
    }

    func testValidWithAndWithoutToken() throws {
        XCTAssertEqual(try parse("pikneo://pair?url=http%3A%2F%2Fbox%3A8787&token=abc").get(),
                       PairingLink(serverURL: "http://box:8787", token: "abc"))
        XCTAssertEqual(try parse("pikneo://pair?url=http%3A%2F%2Fbox%3A8787%2F").get(),
                       PairingLink(serverURL: "http://box:8787", token: nil))
    }

    func testOldSchemeFromBeforeTheRenameIsAccepted() throws {
        XCTAssertEqual(try parse("powermon://pair?url=http%3A%2F%2Fbox%3A8787&token=abc").get(),
                       PairingLink(serverURL: "http://box:8787", token: "abc"))
        XCTAssertEqual(try parse("PIKNEO://pair?url=http%3A%2F%2Fbox").get().serverURL, "http://box")
        XCTAssertEqual(parse("other://pair?url=http%3A%2F%2Fbox"), .failure(.wrongScheme))
    }

    func testRoundTripPortPathAndTokenChars() throws {
        let got = try parse(link(url: "https://nas.example:9443/power/", token: "a-b_c=d==")).get()
        XCTAssertEqual(got, PairingLink(serverURL: "https://nas.example:9443/power", token: "a-b_c=d=="))
    }

    func testRejections() {
        XCTAssertEqual(parse("http://pair?url=http%3A%2F%2Fbox"), .failure(.wrongScheme))
        XCTAssertEqual(parse("pikneo://connect?url=http%3A%2F%2Fbox"), .failure(.wrongHost))
        XCTAssertEqual(parse("pikneo://pair?token=abc"), .failure(.missingURL))
        for bad in ["javascript:alert(1)", "file:///etc/passwd", "ftp://box",
                    "http://user:pw@box:8787", "http://box#frag", "http:///nohost"] {
            guard case .failure(.badURL) = parse(link(url: bad)) else {
                return XCTFail("accepted \(bad)")
            }
        }
        guard case .failure(.badToken) = parse(link(url: "http://box", token: String(repeating: "a", count: 300))),
              case .failure(.badToken) = parse(link(url: "http://box", token: "a b")),
              case .failure(.badToken) = parse(link(url: "http://box", token: "a\tb")),
              case .failure(.badToken) = parse("pikneo://pair?url=http%3A%2F%2Fbox&token=")
        else { return XCTFail("bad token accepted") }
    }

    func testUnknownParametersIgnored() throws {
        XCTAssertEqual(try parse("pikneo://pair?x=1&url=http%3A%2F%2Fbox&y=2").get().serverURL, "http://box")
    }

    func testPromptFirstTime() {
        let p = pairingPrompt(for: PairingLink(serverURL: "http://box:8787", token: "secret"), current: nil)
        XCTAssertTrue(p.message.contains("http://box:8787"))
        XCTAssertTrue(p.message.contains("A token is included."))
        XCTAssertFalse(p.message.contains("secret"))
        XCTAssertFalse(p.message.contains("replaces"))
        XCTAssertTrue(pairingPrompt(for: PairingLink(serverURL: "http://box", token: nil), current: nil)
            .message.contains("No token is included."))
    }

    func testPromptReplacingDifferentServer() {
        let p = pairingPrompt(for: PairingLink(serverURL: "http://evil.example", token: nil),
                              current: URL(string: "http://home:8787/"))
        XCTAssertTrue(p.message.contains("replaces"))
        XCTAssertTrue(p.message.contains("http://home:8787"))
        XCTAssertTrue(p.message.contains("http://evil.example"))
    }
}
