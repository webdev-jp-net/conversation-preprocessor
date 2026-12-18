import Foundation
import Security

let args = CommandLine.arguments
guard args.count == 3, args[2].hasSuffix(".apps.googleusercontent.com") else { exit(1) }
let key: [String: Any] = [
    kSecClass as String: kSecClassGenericPassword,
    kSecAttrService as String: "movie-analytics.google-drive.readonly.refresh",
    kSecAttrAccount as String: args[2]
]
switch args[1] {
case "read":
    guard isatty(STDOUT_FILENO) == 0 else { exit(1) }
    var query = key
    query[kSecReturnData as String] = true
    var result: CFTypeRef?
    let status = SecItemCopyMatching(query as CFDictionary, &result)
    if status == errSecItemNotFound { exit(2) }
    guard status == errSecSuccess, let data = result as? Data else { exit(1) }
    FileHandle.standardOutput.write(data)
case "save":
    guard isatty(STDIN_FILENO) == 0 else { exit(1) }
    let data = FileHandle.standardInput.readDataToEndOfFile()
    guard !data.isEmpty else { exit(1) }
    let values = [kSecValueData as String: data]
    var item = key
    item[kSecAttrAccessible as String] = kSecAttrAccessibleWhenUnlockedThisDeviceOnly
    item[kSecValueData as String] = data
    var status = SecItemAdd(item as CFDictionary, nil)
    if status == errSecDuplicateItem {
        status = SecItemUpdate(key as CFDictionary, values as CFDictionary)
    }
    guard status == errSecSuccess else { exit(1) }
default: exit(1)
}
