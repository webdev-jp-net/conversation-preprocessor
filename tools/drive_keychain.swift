import Foundation
import Security

func fail(_ message: String) -> Never {
    FileHandle.standardError.write(Data((message + "\n").utf8))
    exit(1)
}

let key: [String: Any] = [
    kSecClass as String: kSecClassGenericPassword,
    kSecAttrService as String: "movie-analytics.google-drive.oauth",
    kSecAttrAccount as String: "desktop-client"
]

func readClient() -> Data {
    var lookup = key
    lookup[kSecReturnData as String] = true
    lookup[kSecMatchLimit as String] = kSecMatchLimitOne
    var item: CFTypeRef?
    let status = SecItemCopyMatching(lookup as CFDictionary, &item)
    guard status == errSecSuccess, let data = item as? Data else {
        fail("キーチェーンの読み取り失敗 (\(status))")
    }
    return data
}

let args = CommandLine.arguments
if args.count == 2 && args[1] == "read" {
    guard isatty(STDOUT_FILENO) == 0 else { fail("端末への出力は禁止です") }
    FileHandle.standardOutput.write(readClient())
} else if args.count == 3 && ["import", "verify", "trash"].contains(args[1]) {
    let source = URL(fileURLWithPath: args[2])
    guard let data = try? Data(contentsOf: source),
          let dict = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
          let installed = dict["installed"] as? [String: Any],
          let id = installed["client_id"] as? String, id.hasSuffix(".apps.googleusercontent.com"),
          let secret = installed["client_secret"] as? String, !secret.isEmpty else {
        fail("デスクトップ用JSONを確認できません")
    }
    if args[1] == "import" {
        var entry = key
        entry[kSecValueData as String] = data
        entry[kSecAttrLabel as String] = "movie-analytics Google Drive OAuth"
        let status = SecItemAdd(entry as CFDictionary, nil)
        guard status == errSecSuccess || status == errSecDuplicateItem else {
            fail("キーチェーン保存失敗 (\(status))")
        }
    }
    guard readClient() == data else { fail("保存済みの内容が異なるため中止しました") }
    print("キーチェーンと元のJSONの全バイト一致を確認しました")
    if args[1] == "trash" {
        guard source.deletingLastPathComponent().standardizedFileURL.path == FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Downloads").path,
              source.lastPathComponent == "client_secret_" + id + ".json",
              (try? source.resourceValues(forKeys: [.isSymbolicLinkKey]).isSymbolicLink) == false
        else { fail("元のダウンロードファイルではありません") }
        do { try FileManager.default.trashItem(at: source, resultingItemURL: nil) }
        catch { fail("ゴミ箱への移動ができませんでした") }
        print("元のJSONをゴミ箱へ移動しました")
    }
} else { fail("操作を指定してください") }
