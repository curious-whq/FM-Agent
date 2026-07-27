#include "MTA/MHP.h"
#include "MTA/TCT.h"
#include "SVF-LLVM/LLVMModule.h"
#include "SVF-LLVM/SVFIRBuilder.h"
#include "SVFIR/SVFIR.h"
#include "WPA/Andersen.h"

#include "llvm/ADT/StringRef.h"
#include "llvm/Bitcode/BitcodeReader.h"
#include "llvm/Demangle/Demangle.h"
#include "llvm/IR/Constants.h"
#include "llvm/IR/DIBuilder.h"
#include "llvm/IR/DebugInfoMetadata.h"
#include "llvm/IR/Function.h"
#include "llvm/IR/IRBuilder.h"
#include "llvm/IR/LLVMContext.h"
#include "llvm/IR/Module.h"
#include "llvm/IR/Verifier.h"
#include "llvm/IRReader/IRReader.h"
#include "llvm/Linker/Linker.h"
#include "llvm/Support/Error.h"
#include "llvm/Support/FileSystem.h"
#include "llvm/Support/FormatVariadic.h"
#include "llvm/Support/JSON.h"
#include "llvm/Support/Path.h"
#include "llvm/Support/SourceMgr.h"
#include "llvm/Support/raw_ostream.h"

#include <algorithm>
#include <fstream>
#include <memory>
#include <set>
#include <string>
#include <utility>
#include <vector>

using namespace llvm;
using namespace SVF;

namespace {

constexpr StringLiteral SyntheticPrefix = "__fm_mhp_";

struct Config {
    std::string mode = "auto";
    std::string output = "function-mhp.json";
    std::string apiFile;
    std::vector<std::string> inputs;
};

struct FunctionRecord {
    Function *llvmFunction;
    const FunObjVar *svfFunction;
    std::string symbol;
    std::string displayName;
    std::string file;
    unsigned line = 0;
    bool isPublicApi = false;
    std::vector<const ICFGNode *> reachableNodes;
};

void printUsage(StringRef program) {
    errs() << "Usage: " << program
           << " [--mode auto|application|library] [--output FILE]"
              " [--api-file FILE] <input.bc|input.ll>...\n";
}

bool parseArgs(int argc, char **argv, Config &config) {
    for (int i = 1; i < argc; ++i) {
        StringRef arg(argv[i]);
        auto readValue = [&](StringRef option) -> StringRef {
            if (arg == option && i + 1 < argc)
                return argv[++i];
            std::string prefix = (option + "=").str();
            if (arg.starts_with(prefix))
                return arg.drop_front(prefix.size());
            return {};
        };

        if (arg == "--help" || arg == "-h") {
            printUsage(argv[0]);
            return false;
        }
        if (arg.starts_with("--mode")) {
            StringRef value = readValue("--mode");
            if (value.empty()) {
                errs() << "--mode requires a value\n";
                return false;
            }
            config.mode = value.str();
        } else if (arg.starts_with("--output")) {
            StringRef value = readValue("--output");
            if (value.empty()) {
                errs() << "--output requires a value\n";
                return false;
            }
            config.output = value.str();
        } else if (arg.starts_with("--api-file")) {
            StringRef value = readValue("--api-file");
            if (value.empty()) {
                errs() << "--api-file requires a value\n";
                return false;
            }
            config.apiFile = value.str();
        } else if (arg.starts_with("-")) {
            errs() << "Unknown option: " << arg << "\n";
            return false;
        } else {
            config.inputs.push_back(arg.str());
        }
    }

    if (config.inputs.empty()) {
        errs() << "At least one LLVM bitcode or IR input is required\n";
        return false;
    }
    if (config.mode != "auto" && config.mode != "application" &&
        config.mode != "library") {
        errs() << "Invalid mode: " << config.mode << "\n";
        return false;
    }
    return true;
}

std::unique_ptr<Module> loadAndLinkModules(const Config &config,
                                           LLVMContext &context) {
    std::unique_ptr<Module> combined;
    for (const std::string &path : config.inputs) {
        SMDiagnostic diagnostic;
        std::unique_ptr<Module> current = parseIRFile(path, diagnostic, context);
        if (!current) {
            diagnostic.print("fm-function-mhp", errs());
            return nullptr;
        }
        if (!combined) {
            combined = std::move(current);
            combined->setModuleIdentifier("fm-function-mhp.linked");
            continue;
        }
        if (Linker::linkModules(*combined, std::move(current))) {
            errs() << "Could not link input module: " << path << "\n";
            return nullptr;
        }
    }
    return combined;
}

bool isSynthetic(const Function &function) {
    return function.getName().starts_with(SyntheticPrefix);
}

bool isDefaultPublicApi(const Function &function) {
    if (function.isDeclaration() || function.isIntrinsic() ||
        function.hasLocalLinkage() || isSynthetic(function))
        return false;
    if (function.getVisibility() == GlobalValue::HiddenVisibility)
        return false;

    StringRef name = function.getName();
    return name != "main" && name != "svf.main" &&
           !name.starts_with("llvm.") &&
           !name.starts_with("_GLOBAL__sub_I_");
}

std::set<std::string> loadApiFile(StringRef path) {
    std::set<std::string> symbols;
    if (path.empty())
        return symbols;

    std::ifstream input(path.str());
    if (!input) {
        errs() << "Could not open API file: " << path << "\n";
        return symbols;
    }

    std::string line;
    while (std::getline(input, line)) {
        StringRef text(line);
        text = text.trim();
        if (!text.empty() && !text.starts_with("#"))
            symbols.insert(text.str());
    }
    return symbols;
}

std::vector<Function *> discoverPublicApis(Module &module,
                                            StringRef apiFile,
                                            bool &valid) {
    std::set<std::string> explicitApis = loadApiFile(apiFile);
    valid = apiFile.empty() || !explicitApis.empty();

    std::vector<Function *> apis;
    for (Function &function : module) {
        bool selected = explicitApis.empty()
                            ? isDefaultPublicApi(function)
                            : explicitApis.count(function.getName().str()) != 0;
        if (selected && !function.isDeclaration() && !function.isIntrinsic())
            apis.push_back(&function);
    }

    if (!explicitApis.empty()) {
        for (const std::string &symbol : explicitApis) {
            Function *function = module.getFunction(symbol);
            if (!function || function->isDeclaration()) {
                errs() << "API symbol has no definition: " << symbol << "\n";
                valid = false;
            }
        }
    }

    std::sort(apis.begin(), apis.end(),
              [](const Function *left, const Function *right) {
                  return left->getName() < right->getName();
              });
    return apis;
}

Function *createSyntheticWorker(Module &module,
                                ArrayRef<Function *> publicApis) {
    LLVMContext &context = module.getContext();
    Type *pointerType = PointerType::getUnqual(context);
    FunctionType *workerType =
        FunctionType::get(pointerType, {pointerType}, false);
    Function *worker = Function::Create(
        workerType, GlobalValue::InternalLinkage,
        "__fm_mhp_api_worker", module);

    GlobalVariable *choice = new GlobalVariable(
        module, Type::getInt32Ty(context), false,
        GlobalValue::InternalLinkage,
        ConstantInt::get(Type::getInt32Ty(context), 0),
        "__fm_mhp_api_choice");

    BasicBlock *entry = BasicBlock::Create(context, "entry", worker);
    BasicBlock *done = BasicBlock::Create(context, "done", worker);
    llvm::IRBuilder<> builder(entry);
    Value *selected = builder.CreateLoad(Type::getInt32Ty(context), choice);
    SwitchInst *dispatch =
        builder.CreateSwitch(selected, done, publicApis.size());

    for (size_t index = 0; index < publicApis.size(); ++index) {
        Function *api = publicApis[index];
        BasicBlock *callBlock =
            BasicBlock::Create(context, "api." + std::to_string(index), worker);
        llvm::IRBuilder<> callBuilder(callBlock);
        std::vector<Value *> arguments;
        arguments.reserve(api->arg_size());
        for (Argument &argument : api->args())
            arguments.push_back(PoisonValue::get(argument.getType()));
        callBuilder.CreateCall(api, arguments);
        callBuilder.CreateBr(done);
        dispatch->addCase(
            ConstantInt::get(Type::getInt32Ty(context), index), callBlock);
    }

    llvm::IRBuilder<> doneBuilder(done);
    doneBuilder.CreateRet(ConstantPointerNull::get(
        cast<PointerType>(pointerType)));
    return worker;
}

void createSyntheticMain(Module &module, Function *worker) {
    LLVMContext &context = module.getContext();
    Type *pointerType = PointerType::getUnqual(context);
    Type *int32Type = Type::getInt32Ty(context);

    FunctionType *pthreadCreateType = FunctionType::get(
        int32Type, {pointerType, pointerType, pointerType, pointerType}, false);
    FunctionCallee pthreadCreate =
        module.getOrInsertFunction("pthread_create", pthreadCreateType);

    FunctionType *mainType = FunctionType::get(int32Type, false);
    Function *main = Function::Create(
        mainType, GlobalValue::ExternalLinkage, "main", module);
    BasicBlock *entry = BasicBlock::Create(context, "entry", main);
    llvm::IRBuilder<> builder(entry);
    AllocaInst *thread1 = builder.CreateAlloca(Type::getInt64Ty(context));
    AllocaInst *thread2 = builder.CreateAlloca(Type::getInt64Ty(context));
    Value *nullPointer =
        ConstantPointerNull::get(cast<PointerType>(pointerType));
    builder.CreateCall(pthreadCreate,
                       {thread1, nullPointer, worker, nullPointer});
    builder.CreateCall(pthreadCreate,
                       {thread2, nullPointer, worker, nullPointer});
    builder.CreateRet(ConstantInt::get(int32Type, 0));
}

std::string sourcePath(const DISubprogram *subprogram) {
    if (!subprogram)
        return {};
    SmallString<256> path(subprogram->getDirectory());
    sys::path::append(path, subprogram->getFilename());
    return path.str().str();
}

bool functionsMayRunInParallel(const FunctionRecord &left,
                               const FunctionRecord &right,
                               MHP &mhp,
                               const TCT &tct) {
    if (left.reachableNodes.empty() || right.reachableNodes.empty())
        return false;

    if (!tct.isCandidateFun(left.svfFunction) &&
        !tct.isCandidateFun(right.svfFunction)) {
        return mhp.mayHappenInParallel(left.reachableNodes.front(),
                                       right.reachableNodes.front());
    }

    for (const ICFGNode *leftNode : left.reachableNodes)
        for (const ICFGNode *rightNode : right.reachableNodes)
            if (mhp.mayHappenInParallel(leftNode, rightNode))
                return true;
    return false;
}

json::Object functionJson(const FunctionRecord &record) {
    json::Object object{
        {"symbol", record.symbol},
        {"display_name", record.displayName},
        {"public_api", record.isPublicApi},
        {"mhp_reachable", !record.reachableNodes.empty()},
    };
    if (!record.file.empty()) {
        object["file"] = record.file;
        object["line"] = record.line;
    }
    return object;
}

bool writeResult(StringRef output,
                 StringRef mode,
                 ArrayRef<FunctionRecord> functions,
                 ArrayRef<std::pair<size_t, size_t>> pairs,
                 ArrayRef<Function *> publicApis,
                 const Config &config) {
    json::Array inputArray;
    for (const std::string &input : config.inputs)
        inputArray.push_back(input);

    json::Array apiArray;
    for (const Function *api : publicApis)
        apiArray.push_back(api->getName().str());

    json::Array functionArray;
    for (const FunctionRecord &record : functions)
        functionArray.push_back(functionJson(record));

    json::Array pairArray;
    for (auto [left, right] : pairs) {
        pairArray.push_back(json::Object{
            {"left", functions[left].symbol},
            {"right", functions[right].symbol},
            {"self_parallel", left == right},
        });
    }

    json::Object root{
        {"schema_version", 1},
        {"analysis",
         json::Object{
             {"kind", "function-level-mhp"},
             {"backend", "SVF"},
             {"mode", mode.str()},
             {"entry", mode == "library" ? "synthetic-open-world" : "main"},
             {"pair_semantics",
              "exists one reachable ICFG node in each function that may "
              "happen in parallel"},
         }},
        {"inputs", std::move(inputArray)},
        {"public_apis", std::move(apiArray)},
        {"functions", std::move(functionArray)},
        {"pairs", std::move(pairArray)},
    };

    std::error_code error;
    raw_fd_ostream stream(output, error, sys::fs::OF_Text);
    if (error) {
        errs() << "Could not open output " << output << ": "
               << error.message() << "\n";
        return false;
    }
    stream << formatv("{0:2}\n", json::Value(std::move(root)));
    return true;
}

} // namespace

int main(int argc, char **argv) {
    Config config;
    if (!parseArgs(argc, argv, config))
        return argc > 1 && (StringRef(argv[1]) == "--help" ||
                            StringRef(argv[1]) == "-h")
                   ? 0
                   : 2;

    LLVMContext context;
    std::unique_ptr<Module> module = loadAndLinkModules(config, context);
    if (!module)
        return 2;

    bool hasMain = module->getFunction("main") &&
                   !module->getFunction("main")->isDeclaration();
    std::string mode =
        config.mode == "auto" ? (hasMain ? "application" : "library")
                              : config.mode;
    if (mode == "application" && !hasMain) {
        errs() << "Application mode requires a defined main function\n";
        return 2;
    }
    if (mode == "library" && hasMain) {
        errs() << "Library mode cannot inject an entry into a module that "
                  "already defines main\n";
        return 2;
    }

    bool apiSelectionValid = true;
    std::vector<Function *> publicApis;
    if (mode == "library") {
        publicApis =
            discoverPublicApis(*module, config.apiFile, apiSelectionValid);
        if (!apiSelectionValid || publicApis.empty()) {
            if (publicApis.empty())
                errs() << "No public API definitions were discovered\n";
            return 2;
        }
        Function *worker = createSyntheticWorker(*module, publicApis);
        createSyntheticMain(*module, worker);
    }

    if (verifyModule(*module, &errs())) {
        errs() << "Input or synthetic module failed LLVM verification\n";
        return 2;
    }

    LLVMModuleSet::buildSVFModule(*module);
    SVFIRBuilder svfirBuilder;
    SVFIR *pag = svfirBuilder.build();
    AndersenWaveDiff *pointerAnalysis =
        AndersenWaveDiff::createAndersenWaveDiff(pag);
    pag->getICFG()->updateCallGraph(pointerAnalysis->getCallGraph());

    std::vector<FunctionRecord> records;
    LLVMModuleSet *moduleSet = LLVMModuleSet::getLLVMModuleSet();
    std::set<std::string> apiSymbols;
    for (const Function *api : publicApis)
        apiSymbols.insert(api->getName().str());

    for (Function &function : *module) {
        if (function.isDeclaration() || function.isIntrinsic() ||
            isSynthetic(function) || function.getName() == "main" ||
            function.getName() == "svf.main")
            continue;

        const FunObjVar *svfFunction = moduleSet->getFunObjVar(&function);
        FunctionRecord record{
            &function,
            svfFunction,
            function.getName().str(),
            demangle(function.getName().str()),
            sourcePath(function.getSubprogram()),
            function.getSubprogram() ? function.getSubprogram()->getLine() : 0,
            apiSymbols.count(function.getName().str()) != 0,
            {},
        };
        records.push_back(std::move(record));
    }
    std::sort(records.begin(), records.end(),
              [](const FunctionRecord &left, const FunctionRecord &right) {
                  return left.symbol < right.symbol;
              });

    std::vector<std::pair<size_t, size_t>> pairs;
    {
        TCT tct(pointerAnalysis);
        MHP mhp(&tct);
        mhp.analyze(pag->getICFG(), pointerAnalysis->getCallGraph());

        for (FunctionRecord &record : records) {
            std::vector<const ICFGNode *> nodes;
            GenericGraphTraits<ICFG *>::getFunICFGNodes(
                pag->getICFG(), record.svfFunction, nodes);
            for (const ICFGNode *node : nodes)
                if (mhp.hasThreadStmtSet(node))
                    record.reachableNodes.push_back(node);
        }

        for (size_t left = 0; left < records.size(); ++left)
            for (size_t right = left; right < records.size(); ++right)
                if (functionsMayRunInParallel(records[left], records[right],
                                              mhp, tct))
                    pairs.emplace_back(left, right);
    }

    bool written = writeResult(config.output, mode, records, pairs, publicApis,
                               config);

    AndersenWaveDiff::releaseAndersenWaveDiff();
    SVFIR::releaseSVFIR();
    LLVMModuleSet::releaseLLVMModuleSet();
    return written ? 0 : 2;
}
