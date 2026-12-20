// macOS 离线中文句向量。只读取标准输入，不下载模型。
import Foundation
import NaturalLanguage

guard let model = NLEmbedding.sentenceEmbedding(for: .simplifiedChinese) else {
    FileHandle.standardError.write(Data("缺少中文句向量模型".utf8))
    exit(2)
}
let input = try JSONDecoder().decode([String].self, from: FileHandle.standardInput.readDataToEndOfFile())
var vectors = [[Double]]()
for text in input {
    guard let vector = model.vector(for: text) else { exit(3) }
    vectors.append(vector)
}
FileHandle.standardOutput.write(try JSONEncoder().encode(vectors))
