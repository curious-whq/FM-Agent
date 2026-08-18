// FM-Agent SVF MHP JSON adapter.
//
// This is deliberately close to SVF's stock svf-llvm/tools/MTA/mta.cpp and
// svf/lib/MTA/MTA.cpp. It builds SVFIR, runs MTA/MHP/LockAnalysis, then emits
// unprotected MHP+alias load/store pairs as JSON for FM-Agent.

#include "SVF-LLVM/LLVMUtil.h"
#include "SVF-LLVM/SVFIRBuilder.h"
#include "WPA/Andersen.h"
#include "MTA/MTA.h"
#include "MTA/MHP.h"
#include "MTA/LockAnalysis.h"
#include "Graphs/ThreadCallGraph.h"
#include "Util/CommandLine.h"
#include "Util/Options.h"
#include "Util/ThreadAPI.h"

#include <algorithm>
#include <cstdlib>
#include <fstream>
#include <sstream>
#include <string>
#include <unordered_set>
#include <vector>

using namespace SVF;

namespace
{

std::string jsonEscape(const std::string& input)
{
    std::ostringstream out;
    for (char ch : input)
    {
        switch (ch)
        {
        case '"': out << "\\\""; break;
        case '\\': out << "\\\\"; break;
        case '\b': out << "\\b"; break;
        case '\f': out << "\\f"; break;
        case '\n': out << "\\n"; break;
        case '\r': out << "\\r"; break;
        case '\t': out << "\\t"; break;
        default:
            if (static_cast<unsigned char>(ch) < 0x20)
            {
                out << "\\u";
                const char* hex = "0123456789abcdef";
                out << "00" << hex[(ch >> 4) & 0xf] << hex[ch & 0xf];
            }
            else
            {
                out << ch;
            }
        }
    }
    return out.str();
}

std::string toString(const SVFStmt* stmt)
{
    return stmt ? stmt->toString() : "";
}

struct SourceLocation
{
    std::string text;
    std::string origin;
};

struct ThreadEdgeInfo
{
    std::string creator;
    std::string threadEntry;
    std::string via;
    std::string sourceLoc;
    NodeID forkSiteNodeId;
    bool indirect;
};

struct MemoryTargets
{
    unsigned stack = 0;
    unsigned heap = 0;
    unsigned global = 0;
    unsigned other = 0;

    bool stackOnly() const
    {
        return stack > 0 && heap == 0 && global == 0 && other == 0;
    }

    std::string classification() const
    {
        if (stackOnly()) return "stack_only";
        if (heap > 0 || global > 0) return "shared_capable";
        if (stack + heap + global + other == 0) return "empty";
        return "unknown";
    }
};

SourceLocation sourceLoc(const SVFStmt* stmt)
{
    if (!stmt)
        return {};

    const ICFGNode* node = stmt->getICFGNode();
    if (node)
    {
        const std::string loc = node->getSourceLoc();
        if (!loc.empty())
            return {loc, "icfg_node"};
    }

    // Some LLVM instructions (notably synthetic-looking stores) do not copy
    // their debug location to the ICFG node.  SVF still keeps the original
    // LLVM/SVF value and basic block, so consult those before declaring the
    // location unavailable.  The origin is emitted to keep this fallback
    // auditable rather than presenting it as exact ICFG metadata.
    if (const SVFVar* value = stmt->getValue())
    {
        const std::string loc = value->getSourceLoc();
        if (!loc.empty())
            return {loc, "svf_value"};
    }
    if (const SVFBasicBlock* bb = stmt->getBB())
    {
        const std::string loc = bb->getSourceLoc();
        if (!loc.empty())
            return {loc, "basic_block"};
    }
    return {};
}

std::string functionName(const ICFGNode* node)
{
    if (!node || !node->getFun())
        return "";
    return node->getFun()->getName();
}

std::string calledFunctionName(const CallICFGNode* node)
{
    if (!node || !node->getCalledFunction())
        return "";
    return node->getCalledFunction()->getName();
}

bool matchesFocus(const SVFStmt* stmt, const std::vector<std::string>& patterns)
{
    if (patterns.empty())
        return true;
    const ICFGNode* node = stmt ? stmt->getICFGNode() : nullptr;
    const SourceLocation loc = sourceLoc(stmt);
    const std::string searchable = functionName(node) + "\n" + loc.text + "\n" + toString(stmt);
    for (const std::string& pattern : patterns)
    {
        if (!pattern.empty() && searchable.find(pattern) != std::string::npos)
            return true;
    }
    return false;
}

MemoryTargets classifyTargets(PointerAnalysis* pta, SVFIR* pag, NodeID pointer)
{
    MemoryTargets result;
    for (NodeID objectId : pta->getPts(pointer))
    {
        const BaseObjVar* object = pag->getBaseObject(objectId);
        if (!object)
            ++result.other;
        else if (SVFUtil::isa<StackObjVar>(object))
            ++result.stack;
        else if (SVFUtil::isa<HeapObjVar>(object))
            ++result.heap;
        else if (object->isGlobalObj())
            ++result.global;
        else
            ++result.other;
    }
    return result;
}

void writeAccess(std::ofstream& out, const char* kind, const SVFStmt* stmt,
                 const ICFGNode* node, const MemoryTargets& targets,
                 const char* trailing)
{
    const SourceLocation loc = sourceLoc(stmt);
    out << "        \"kind\": \"" << kind << "\",\n";
    out << "        \"stmt\": \"" << jsonEscape(toString(stmt)) << "\",\n";
    out << "        \"source_loc\": \"" << jsonEscape(loc.text) << "\",\n";
    out << "        \"source_loc_origin\": \"" << jsonEscape(loc.origin) << "\",\n";
    out << "        \"function\": \"" << jsonEscape(functionName(node)) << "\",\n";
    out << "        \"memory_targets\": {\n";
    out << "          \"classification\": \"" << targets.classification() << "\",\n";
    out << "          \"stack\": " << targets.stack << ",\n";
    out << "          \"heap\": " << targets.heap << ",\n";
    out << "          \"global\": " << targets.global << ",\n";
    out << "          \"other\": " << targets.other << "\n";
    out << "        },\n";
    out << "        \"icfg_node_id\": " << (node ? node->getId() : 0) << ",\n";
    out << "        \"stmt_id\": " << (stmt ? stmt->getEdgeID() : 0) << "\n";
    out << trailing;
}

void stripFmOptions(int argc, char** argv, std::string& jsonPath,
                    unsigned& maxPairs, std::vector<std::string>& focusPatterns,
                    std::vector<char*>& svfArgv)
{
    svfArgv.push_back(argv[0]);
    for (int i = 1; i < argc; ++i)
    {
        std::string arg = argv[i];
        if (arg == "--fm-json" && i + 1 < argc)
        {
            jsonPath = argv[++i];
        }
        else if (arg == "--fm-max-pairs" && i + 1 < argc)
        {
            maxPairs = static_cast<unsigned>(std::strtoul(argv[++i], nullptr, 10));
        }
        else if (arg == "--fm-focus" && i + 1 < argc)
        {
            focusPatterns.emplace_back(argv[++i]);
        }
        else
        {
            svfArgv.push_back(argv[i]);
        }
    }
}

} // namespace

int main(int argc, char** argv)
{
    std::string jsonPath = "svf_mhp.json";
    unsigned maxPairs = 1000;
    std::vector<std::string> focusPatterns;
    std::vector<char*> svfArgv;
    stripFmOptions(argc, argv, jsonPath, maxPairs, focusPatterns, svfArgv);

    std::vector<std::string> moduleNameVec = OptionBase::parseOptions(
        static_cast<int>(svfArgv.size()), svfArgv.data(),
        "FM-Agent SVF MHP JSON Adapter", "[options] <input-bitcode...>");

    LLVMModuleSet::buildSVFModule(moduleNameVec);
    SVFIRBuilder builder;
    SVFIR* pag = builder.build();

    MTA mta;
    mta.runOnModule(pag);

    MHP* mhp = mta.getMHP();
    LockAnalysis* locks = mta.getLockAnalysis();
    PointerAnalysis* pta = AndersenWaveDiff::createAndersenWaveDiff(pag);

    std::vector<ThreadEdgeInfo> threadEdges;
    ThreadCallGraph* tcg = mhp->getThreadCallGraph();
    for (auto siteIt = tcg->forksitesBegin(); siteIt != tcg->forksitesEnd(); ++siteIt)
    {
        const CallICFGNode* forkSite = *siteIt;
        const ValVar* forkedFun = tcg->getThreadAPI()->getForkedFun(forkSite);
        const bool indirect = !SVFUtil::isa<FunValVar>(forkedFun);
        for (auto edgeIt = tcg->getForkEdgeBegin(forkSite);
             edgeIt != tcg->getForkEdgeEnd(forkSite); ++edgeIt)
        {
            const CallGraphNode* entryNode = (*edgeIt)->getDstNode();
            const FunObjVar* entryFun = entryNode ? entryNode->getFunction() : nullptr;
            threadEdges.push_back({
                functionName(forkSite),
                entryFun ? entryFun->getName() : "",
                calledFunctionName(forkSite),
                forkSite ? forkSite->getSourceLoc() : "",
                forkSite ? forkSite->getId() : 0,
                indirect,
            });
        }
    }

    Set<const LoadStmt*> loads;
    Set<const StoreStmt*> stores;

    for (const auto& item : *PAG::getPAG()->getCallGraph())
    {
        const FunObjVar* fun = item.second->getFunction();
        for (auto bbItem : *fun)
        {
            const SVFBasicBlock* svfbb = bbItem.second;
            for (const ICFGNode* node : svfbb->getICFGNodeList())
            {
                for (const SVFStmt* stmt : pag->getSVFStmtList(node))
                {
                    if (const LoadStmt* load = SVFUtil::dyn_cast<LoadStmt>(stmt))
                        loads.insert(load);
                    else if (const StoreStmt* store = SVFUtil::dyn_cast<StoreStmt>(stmt))
                        stores.insert(store);
                }
            }
        }
    }

    // SVF's Set stores statement pointers.  Pointer order varies with process
    // layout, which made a bounded "first N" result differ across identical
    // runs.  Statement IDs are stable for a fixed bitcode input.
    std::vector<const LoadStmt*> orderedLoads(loads.begin(), loads.end());
    std::vector<const StoreStmt*> orderedStores(stores.begin(), stores.end());
    std::sort(orderedLoads.begin(), orderedLoads.end(),
              [](const LoadStmt* lhs, const LoadStmt* rhs) {
                  return lhs->getEdgeID() < rhs->getEdgeID();
              });
    std::sort(orderedStores.begin(), orderedStores.end(),
              [](const StoreStmt* lhs, const StoreStmt* rhs) {
                  return lhs->getEdgeID() < rhs->getEdgeID();
              });
    std::vector<const LoadStmt*> focusedLoads;
    std::vector<const StoreStmt*> focusedStores;
    if (!focusPatterns.empty())
    {
        for (const LoadStmt* load : orderedLoads)
            if (matchesFocus(load, focusPatterns)) focusedLoads.push_back(load);
        for (const StoreStmt* store : orderedStores)
            if (matchesFocus(store, focusPatterns)) focusedStores.push_back(store);
    }

    std::ofstream out(jsonPath);
    out << "{\n";
    out << "  \"schema_version\": 1,\n";
    out << "  \"bitcode\": [";
    for (size_t i = 0; i < moduleNameVec.size(); ++i)
    {
        if (i) out << ", ";
        out << "\"" << jsonEscape(moduleNameVec[i]) << "\"";
    }
    out << "],\n";
    out << "  \"summary\": {\n";
    out << "    \"load_count\": " << loads.size() << ",\n";
    out << "    \"store_count\": " << stores.size() << ",\n";
    out << "    \"thread_edge_count\": " << threadEdges.size() << "\n";
    out << "  },\n";
    out << "  \"thread_edges\": [\n";
    for (size_t i = 0; i < threadEdges.size(); ++i)
    {
        const ThreadEdgeInfo& edge = threadEdges[i];
        if (i) out << ",\n";
        out << "    {\n";
        out << "      \"creator\": \"" << jsonEscape(edge.creator) << "\",\n";
        out << "      \"thread_entry\": \"" << jsonEscape(edge.threadEntry) << "\",\n";
        out << "      \"via\": \"" << jsonEscape(edge.via) << "\",\n";
        out << "      \"source_loc\": \"" << jsonEscape(edge.sourceLoc) << "\",\n";
        out << "      \"fork_site_icfg_node_id\": " << edge.forkSiteNodeId << ",\n";
        out << "      \"indirect\": " << (edge.indirect ? "true" : "false") << "\n";
        out << "    }";
    }
    out << "\n  ],\n";
    out << "  \"race_candidates\": [\n";

    unsigned emitted = 0;
    unsigned mhpAliasPairs = 0;
    unsigned stackLocalPairsFiltered = 0;
    bool truncated = false;
    size_t queriedPairCount = 0;
    auto processPair = [&](const LoadStmt* load, const StoreStmt* store) -> bool
    {
        ++queriedPairCount;
        const ICFGNode* loadNode = load->getICFGNode();
        const ICFGNode* storeNode = store->getICFGNode();
        if (SVFUtil::isa<GlobalICFGNode>(loadNode) ||
            SVFUtil::isa<GlobalICFGNode>(storeNode))
            return false;

        bool isMHP = mhp->mayHappenInParallelInst(loadNode, storeNode);
        if (!isMHP)
            return false;
        bool aliases = pta->alias(load->getRHSVarID(), store->getLHSVarID());
        if (!aliases)
            return false;

        ++mhpAliasPairs;
        const MemoryTargets loadTargets = classifyTargets(pta, pag, load->getRHSVarID());
        const MemoryTargets storeTargets = classifyTargets(pta, pag, store->getLHSVarID());
        if (loadTargets.stackOnly() && storeTargets.stackOnly())
        {
            ++stackLocalPairsFiltered;
            return false;
        }
        bool protectedByLock = locks->isProtectedByCommonLock(loadNode, storeNode);
        if (protectedByLock)
            return false;

        if (emitted)
            out << ",\n";
        out << "    {\n";
        out << "      \"mhp\": true,\n";
        out << "      \"alias\": true,\n";
        out << "      \"protected_by_common_lock\": false,\n";
        out << "      \"store\": {\n";
        writeAccess(out, "store", store, storeNode, storeTargets, "      },\n");
        out << "      \"load\": {\n";
        writeAccess(out, "load", load, loadNode, loadTargets, "      }\n");
        out << "    }";
        ++emitted;
        if (maxPairs > 0 && emitted >= maxPairs)
        {
            truncated = true;
            return true;
        }
        return false;
    };

    auto processRanges = [&](const auto& rangeLoads, const auto& rangeStores) -> bool
    {
        for (const LoadStmt* load : rangeLoads)
            for (const StoreStmt* store : rangeStores)
                if (processPair(load, store)) return true;
        return false;
    };

    if (focusPatterns.empty())
    {
        processRanges(orderedLoads, orderedStores);
    }
    else
    {
        bool stopped = processRanges(focusedLoads, orderedStores);
        if (!stopped)
        {
            const std::unordered_set<const LoadStmt*> focusedLoadSet(
                focusedLoads.begin(), focusedLoads.end());
            for (const LoadStmt* load : orderedLoads)
            {
                if (focusedLoadSet.count(load))
                    continue;
                for (const StoreStmt* store : focusedStores)
                    if (processPair(load, store)) { stopped = true; break; }
                if (stopped) break;
            }
        }
    }

    out << "\n  ],\n";
    out << "  \"summary_extra\": {\n";
    out << "    \"mhp_alias_pairs\": " << mhpAliasPairs << ",\n";
    out << "    \"stack_local_pairs_filtered\": " << stackLocalPairsFiltered << ",\n";
    out << "    \"unprotected_race_candidates\": " << emitted << ",\n";
    out << "    \"max_pairs\": " << maxPairs << ",\n";
    out << "    \"focus_patterns\": [";
    for (size_t i = 0; i < focusPatterns.size(); ++i)
    {
        if (i) out << ", ";
        out << "\"" << jsonEscape(focusPatterns[i]) << "\"";
    }
    out << "],\n";
    out << "    \"focused_load_count\": " << focusedLoads.size() << ",\n";
    out << "    \"focused_store_count\": " << focusedStores.size() << ",\n";
    out << "    \"queried_pair_count\": " << queriedPairCount << ",\n";
    out << "    \"truncated\": " << (truncated ? "true" : "false") << "\n";
    out << "  }\n";
    out << "}\n";
    out.close();

    LLVMModuleSet::releaseLLVMModuleSet();
    return 0;
}
